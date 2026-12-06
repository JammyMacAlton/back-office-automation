"""Run orchestration for PrivateCompany2 combined conversion (manual + RAM efficiency)."""

from __future__ import annotations

import csv
import os
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue

import pandas as pd
from typing import Callable

from memory_stats import format_ram_strip, get_memory_stats, is_sluggish
from qol_helpers import (
    ALREADY_CONVERTED_ERROR_TYPE,
    FIX_ACTION_MAP,
    CSV_PREFLIGHT_PRIMARY_FAILURE,
    EMAIL_FALLBACK_ERROR_TYPE,
    LOAN_ID_CAPTURE_ERROR_TYPE,
    LOAN_ID_ERROR_TOKEN,
    EtaTracker,
    LoanIdClaimTracker,
    _read_result_rows,
    _rerun_failure_rows,
    apply_batch_loan_id_duplicate_warnings,
    is_rerun_eligible,
    preflight_error_type,
    coerce_complete_id_for_export,
    normalize_complete_id_value,
    publish_complete_results,
    publish_fixes_workbook,
    resolve_email_fallback_fix_action_from_row,
    resolve_fix_action,
    resolve_live_autofix_retry_enabled,
    resolve_loan_id_capture_fix_action_from_row,
    resolve_master_sales_log_path,
)
from thread_ram_supervisor import (
    MANUAL_IN_FLIGHT_STALL_SEC,
    STAGGER_HIGH_RAM_SECONDS,
    STAGGER_SECONDS,
    supervise_ram_efficiency,
    watch_in_flight_stall,
)

try:
    from command_center.csv_write import write_with_retry
except ImportError:
    write_with_retry = None  # type: ignore[misc, assignment]

try:
    from command_center import thread_supervision as ts
except ImportError:
    ts = None  # standalone GUI without hub on path

RESULT_FIELDNAMES = [
    "quote_id",
    "loan_id",
    "name",
    "policy_type",
    "policy_number",
    "status",
    "error_type",
    "error_message",
    "payment_stage",
    "primary_failure",
    "fix_action",
    "rerun_eligible",
    "timestamp",
    "vin",
    "email_used",
    "notes",
    "worker",
]


def _quote_id_from_row(row: dict) -> str:
    from privatecompany2_combined_conversion import row_get_ci

    return normalize_complete_id_value(row_get_ci(row, "Quote ID", "QuoteId", "quote_id"))


def _policy_number_from_row(row: dict) -> str:
    from privatecompany2_combined_conversion import row_get_ci

    return str(row_get_ci(row, "Policy Number", "policy_number") or "").strip()


def _loan_id_from_row(row: dict) -> str:
    from privatecompany2_combined_conversion import row_get_ci

    return normalize_complete_id_value(row_get_ci(row, "Loan ID", "Loan Id", "loan_id"))


def _attach_fix_action(rec: dict) -> dict:
    error_type = str(rec.get("error_type") or "")
    status = str(rec.get("status") or "").upper()
    if status == "FAIL":
        rec["fix_action"] = resolve_fix_action(
            error_type,
            str(rec.get("error_message") or ""),
        )
        rec["rerun_eligible"] = "yes" if is_rerun_eligible(error_type) else "no"
    elif status == "INCOMPLETE":
        if error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
            rec["fix_action"] = resolve_loan_id_capture_fix_action_from_row(rec)
        else:
            rec["fix_action"] = (
                "Converted but incomplete — look up in PrivateCompany2. No re-run."
            )
        rec["rerun_eligible"] = "no"
    elif error_type == ALREADY_CONVERTED_ERROR_TYPE:
        rec["fix_action"] = FIX_ACTION_MAP[ALREADY_CONVERTED_ERROR_TYPE]
        rec["rerun_eligible"] = "no"
    elif error_type == EMAIL_FALLBACK_ERROR_TYPE:
        rec["fix_action"] = resolve_email_fallback_fix_action_from_row(rec)
        rec["rerun_eligible"] = "no"
    elif error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
        rec["fix_action"] = resolve_loan_id_capture_fix_action_from_row(rec)
        rec["rerun_eligible"] = "no"
    else:
        rec["fix_action"] = ""
        rec["rerun_eligible"] = "no"
    return rec


def run_conversion(
    df,
    email: str,
    password: str,
    headless: bool,
    mode: str,
    csv_path: str,
    *,
    worker_mode: str,
    max_workers: int,
    low_resource: bool,
    app_ref,
    log: Callable[[str], None],
    on_progress: Callable[..., None],
    on_eta: Callable[[str], None] | None = None,
    on_ram_strip: Callable[[str], None] | None = None,
    on_worker_count: Callable[[int], None] | None = None,
    on_result: Callable[[dict], None] | None = None,
    bots_register: Callable | None = None,
    bots_clear: Callable | None = None,
    stop_event: threading.Event | None = None,
    auto_open_complete: bool = True,
    privatecompany2_store: str = "",
) -> dict:
    from privatecompany2_combined_conversion import PrivateCompany2Bot, resolve_row_mode, validate_mixed_row

    total = len(df)
    preflight_pending: list[tuple[int, dict, str]] = []
    runnable: list[tuple[int, dict]] = []
    for i, (_, row_series) in enumerate(df.iterrows(), start=1):
        row = {k: ("" if pd.isna(v) else v) for k, v in row_series.to_dict().items()}
        if mode == "mixed":
            pre_err = validate_mixed_row(row)
            if pre_err:
                preflight_pending.append((i, row, pre_err))
                continue
        runnable.append((i, row))
    runnable_total = len(runnable)
    max_workers = max(1, min(12, int(max_workers or 1)))
    max_workers = max(1, min(max_workers, runnable_total if runnable_total else 1))
    worker_mode = str(worker_mode or "manual").strip().lower()
    if worker_mode not in ("manual", "ram_efficiency"):
        worker_mode = "manual"

    # Stream into the bot's own runs folder, not next to the input. Writing it
    # beside the input left two CSVs there once _Complete.csv was published.
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        run_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs", stamp)
        os.makedirs(run_dir, exist_ok=True)
    except Exception:  # noqa: BLE001
        run_dir = os.path.dirname(csv_path) or "."
    out_path = os.path.join(run_dir, f"privatecompany2_run_{stamp}.csv")
    try:
        from command_center.csv_write import snapshot_input_csv

        snapshot_input_csv(csv_path, run_dir)
    except Exception:
        pass
    log(f"Streaming results to: {out_path}")
    log(f"Mode: {mode.upper()} | rows: {total} | worker_mode: {worker_mode} | max_workers: {max_workers}")
    if preflight_pending:
        log(
            f"Preflight skip: {len(preflight_pending)} row(s) — see Fixes workbook after run"
        )

    job_q: Queue = Queue()
    supervision_items: list[dict] = []
    for i, row in runnable:
        job_q.put((i, row))
        supervision_items.append({"row": i, "_queue_payload": (i, row)})

    sup_st: dict = {
        "job_queue": job_q,
        "results": [],
        "stop_event": stop_event,
        "threads": [],
        "next_worker_id": max_workers + 1,
    }
    if ts is not None:
        ts.init_supervision_fields(
            sup_st,
            items=supervision_items,
            worker_target=max_workers,
            id_keys=("quote_id", "loan_id"),
            queue_key="job_queue",
        )

    write_lock = threading.Lock()
    count_lock = threading.Lock()
    success_count = 0
    fail_count = 0
    incomplete_count = 0
    alert_count = 0
    email_alert_count = 0
    loan_id_alert_count = 0
    done_count = 0
    recorded_quote_ids: set[str] = set()
    active_workers = 0
    active_lock = threading.Lock()
    if stop_event is None:
        stop_event = threading.Event()
    bots_lock = threading.Lock()
    registered_bots: list = []
    loan_id_claims = LoanIdClaimTracker()

    eta = EtaTracker(total, max_workers if worker_mode == "manual" else 1)
    incomplete = False
    published_path: Path | None = None
    fixes_path: Path | None = None

    def set_active(n: int) -> None:
        nonlocal active_workers
        with active_lock:
            active_workers = n
        if on_worker_count:
            on_worker_count(n)
        eta.set_workers(max(n, 1))
        mem = get_memory_stats()
        if on_ram_strip:
            on_ram_strip(format_ram_strip(mem, n))

    def bump_progress(done: int) -> None:
        on_progress(done, total, success_count, fail_count, incomplete_count)
        if on_eta:
            on_eta(eta.format_line())

    def _preflight_fail_rec(i: int, row: dict, message: str) -> dict:
        name = f"{row.get('Customer First Name', '')} {row.get('Customer Last Name', '')}".strip()
        try:
            row_mode = resolve_row_mode(row) if mode == "mixed" else mode
        except ValueError:
            row_mode = str(row.get("Policy Type", "") or "")
        error_type = preflight_error_type(message)
        fail_rec = {
            "quote_id": _quote_id_from_row(row),
            "loan_id": _loan_id_from_row(row),
            "name": name,
            "policy_type": row_mode,
            "policy_number": _policy_number_from_row(row),
            "status": "FAIL",
            "error_type": error_type,
            "error_message": message,
            "payment_stage": "",
            "primary_failure": CSV_PREFLIGHT_PRIMARY_FAILURE,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "vin": str(row.get("VIN", "")).strip() if row_mode == "auto" else "",
            "email_used": "",
            "notes": "QoL-N42 preflight skip (CSV not sent to PrivateCompany2)",
            "worker": 0,
        }
        return _attach_fix_action(fail_rec)

    def _unfinished_fail_rec(i: int, row: dict, message: str, worker_id: int = 0) -> dict:
        name = f"{row.get('Customer First Name', '')} {row.get('Customer Last Name', '')}".strip()
        try:
            row_mode = resolve_row_mode(row) if mode == "mixed" else mode
        except ValueError:
            row_mode = str(row.get("Policy Type", "") or "")
        fail_rec = {
            "quote_id": _quote_id_from_row(row),
            "loan_id": _loan_id_from_row(row),
            "name": name,
            "policy_type": row_mode,
            "policy_number": _policy_number_from_row(row),
            "status": "FAIL",
            "error_type": "worker_stalled",
            "error_message": message,
            "payment_stage": "",
            "primary_failure": "worker_stalled",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "vin": str(row.get("VIN", "")).strip() if str(row_mode).lower() == "auto" else "",
            "email_used": "",
            "notes": "FS-B36 worker stalled or Stop mid-row (CSV not finished)",
            "worker": worker_id,
        }
        return _attach_fix_action(fail_rec)

    def quit_registered_bots() -> None:
        with bots_lock:
            bots = list(registered_bots)
        for bot in bots:
            driver = getattr(bot, "driver", None)
            if driver is None:
                continue
            try:
                driver.quit()
            except Exception:
                pass

    def process_one(bot, i: int, row: dict, worker_id: int) -> dict:
        name = f"{row.get('Customer First Name', '')} {row.get('Customer Last Name', '')}".strip()
        if mode == "mixed":
            try:
                row_mode = resolve_row_mode(row)
            except ValueError as exc:
                fail_rec = {
                    "quote_id": _quote_id_from_row(row),
                    "loan_id": _loan_id_from_row(row),
                    "name": name,
                    "policy_type": str(row.get("Policy Type", "") or ""),
                    "policy_number": _policy_number_from_row(row),
                    "status": "FAIL",
                    "error_type": "policy_type",
                    "error_message": str(exc),
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "vin": str(row.get("VIN", "")).strip(),
                    "email_used": "",
                    "notes": "",
                    "worker": worker_id,
                }
                return _attach_fix_action(fail_rec)
        else:
            row_mode = mode
        bot.mode = row_mode
        vin = str(row.get("VIN", "")).strip() if row_mode == "auto" else ""
        log("=" * 60)
        log(f"[W{worker_id}] Processing row {i}/{total}: {name} [{row_mode.upper()}]")
        job_started = time.monotonic()
        result = bot.process_row(row)
        elapsed = time.monotonic() - job_started
        rec = {
            "quote_id": _quote_id_from_row(row),
            "loan_id": str(result.get("loan_id", "") or _loan_id_from_row(row)).strip(),
            "name": name,
            "policy_type": row_mode,
            "policy_number": _policy_number_from_row(row),
            "status": result["status"],
            "error_type": result.get("error_type", ""),
            "error_message": result.get("error_message", ""),
            "payment_stage": result.get("payment_stage", ""),
            "primary_failure": result.get("primary_failure", ""),
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "vin": vin,
            "email_used": result.get("email_used", ""),
            "notes": result.get("notes", ""),
            "worker": worker_id,
        }
        eta.on_job_done(elapsed)
        return _attach_fix_action(rec)

    def record_result(rec: dict, writer, handle) -> None:
        nonlocal success_count, fail_count, incomplete_count, alert_count, email_alert_count, loan_id_alert_count, done_count
        qid = str(rec.get("quote_id") or "").strip()
        with count_lock:
            if qid and qid in recorded_quote_ids:
                log(f"FS-B36: skip duplicate result for quote {qid}")
                return
            if qid:
                recorded_quote_ids.add(qid)
            status = str(rec.get("status") or "").upper()
            if status == "SUCCESS":
                success_count += 1
                error_type = str(rec.get("error_type") or "")
                if error_type == EMAIL_FALLBACK_ERROR_TYPE:
                    alert_count += 1
                    email_alert_count += 1
                elif error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
                    alert_count += 1
                    loan_id_alert_count += 1
            elif status == "INCOMPLETE":
                incomplete_count += 1
                if str(rec.get("error_type") or "") == LOAN_ID_CAPTURE_ERROR_TYPE:
                    loan_id_alert_count += 1
            else:
                fail_count += 1
            done_count += 1
            done = done_count
        with write_lock:
            def _flush_row() -> None:
                out = dict(rec)
                out["quote_id"] = coerce_complete_id_for_export(out.get("quote_id"))
                out["loan_id"] = coerce_complete_id_for_export(out.get("loan_id"))
                writer.writerow(out)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except Exception:
                    pass

            if write_with_retry is not None:
                write_with_retry(_flush_row)
            else:
                _flush_row()
        log_msg = f"[W{rec['worker']}] {rec['status']}: {rec['name']} [{str(rec['policy_type']).upper()}]"
        if str(rec.get("loan_id") or "") == LOAN_ID_ERROR_TOKEN:
            log_msg += " (loan_id=LOAN_ID_ERROR)"
        log(log_msg)
        if on_result:
            on_result(rec)
        if ts is not None:
            sup_st.setdefault("results", []).append(
                {"quote_id": rec.get("quote_id", ""), "loan_id": rec.get("loan_id", "")}
            )
        bump_progress(done)

    def worker_main(worker_id: int, retire_event: threading.Event | None, stagger_sec: float) -> None:
        bot = None
        try:
            # Interruptible: a plain sleep here kept new workers launching Chrome
            # for seconds after Stop was pressed.
            if stagger_sec > 0 and stop_event.wait(stagger_sec):
                return
            if stop_event.is_set():
                return
            if job_q.empty():
                log(f"[W{worker_id}] No queued rows — not launching Chrome.")
                return
            log(f"[W{worker_id}] Launching Chrome…")
            start_mode = "auto" if mode == "mixed" else mode
            bot = PrivateCompany2Bot(
                log,
                headless=headless,
                mode=start_mode,
                low_resource=low_resource,
                privatecompany2_store=privatecompany2_store,
            )
            bot.live_autofix_retry = resolve_live_autofix_retry_enabled()
            bot.loan_id_claims = loan_id_claims
            bot.runs_dir = run_dir
            bot.app_ref = app_ref
            bot.stop_event = stop_event
            bot.creds = (email, password)
            # Always track the live bot so Stop can quit its driver. Threads
            # cannot be killed, so quitting the driver is the only way to break
            # a worker out of a blocking Selenium call.
            with bots_lock:
                registered_bots.append(bot)
                if bots_register:
                    bots_register(registered_bots)
            bot.sign_in(email, password)
            bot.start_watchers()
            log(f"[W{worker_id}] Ready")

            while not stop_event.is_set():
                if retire_event is not None and retire_event.is_set():
                    log(f"[W{worker_id}] Retiring after RAM scale-down signal.")
                    break
                # 8.16.19: a closed browser used to fail every row this worker took after it.
                # Check before taking a row; if the restart fails, exit and leave rows queued
                # for the other workers.
                if not bot._check_chrome_alive():
                    if stop_event.is_set():
                        break
                    log(f"[W{worker_id}] Browser is closed — restarting it before the next row.")
                    try:
                        bot.restart_browser_and_login()
                    except Exception as exc:
                        log(f"[W{worker_id}] ✗ Browser restart failed ({exc}) — worker exiting; rows stay queued.")
                        break
                try:
                    i, row = job_q.get_nowait()
                except Empty:
                    break
                if ts is not None:
                    ts.set_worker_in_flight(sup_st, worker_id, str(i))
                try:
                    rec = process_one(bot, i, row, worker_id)
                    record_result(rec, writer_ref["writer"], writer_ref["handle"])
                except Exception as exc:
                    log(f"[W{worker_id}] ✗ Worker row error: {exc}")
                    traceback.print_exc()
                    rec = _unfinished_fail_rec(i, row, str(exc), worker_id)
                    record_result(rec, writer_ref["writer"], writer_ref["handle"])
                finally:
                    if ts is not None:
                        ts.clear_worker_in_flight(sup_st, worker_id)
                    try:
                        job_q.task_done()
                    except Exception:
                        pass
                if retire_event is not None and retire_event.is_set():
                    log(f"[W{worker_id}] Row finished — retiring.")
                    break
        except Exception as exc:
            log(f"[W{worker_id}] ✗ Worker fatal: {exc}")
            traceback.print_exc()
            if ts is not None:
                ts.handle_worker_error(sup_st, {"worker_id": worker_id}, ("row", "quote_id", "loan_id"))
        finally:
            if bot:
                try:
                    bot.close()
                except Exception:
                    pass
            with bots_lock:
                if bot in registered_bots:
                    registered_bots.remove(bot)
                if bots_register:
                    bots_register(registered_bots)

    writer_ref: dict = {"writer": None, "handle": None}

    try:
        with open(out_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=RESULT_FIELDNAMES)
            writer.writeheader()
            handle.flush()
            writer_ref["writer"] = writer
            writer_ref["handle"] = handle

            for i, row, pre_msg in preflight_pending:
                record_result(_preflight_fail_rec(i, row, pre_msg), writer, handle)

            if worker_mode == "manual":
                mem = get_memory_stats()
                stagger = STAGGER_HIGH_RAM_SECONDS if is_sluggish(mem, None) else STAGGER_SECONDS
                set_active(max_workers)
                threads: list[threading.Thread] = []
                for wid in range(1, max_workers + 1):
                    t = threading.Thread(
                        target=worker_main,
                        args=(wid, None, (wid - 1) * stagger),
                        daemon=True,
                        name=f"PC2-Worker-{wid}",
                    )
                    threads.append(t)
                    sup_st["threads"] = threads
                    t.start()

                def _manual_work_left() -> bool:
                    with count_lock:
                        return done_count < total

                def _manual_queued() -> bool:
                    return not job_q.empty()

                stall_guard = threading.Thread(
                    target=watch_in_flight_stall,
                    kwargs={
                        "threads_fn": lambda: list(sup_st.get("threads") or threads),
                        "work_left_fn": _manual_work_left,
                        "queued_fn": _manual_queued,
                        "quit_live_fn": quit_registered_bots,
                        "stop_event": stop_event,
                        "log": log,
                        "stall_sec": MANUAL_IN_FLIGHT_STALL_SEC,
                    },
                    daemon=True,
                    name="PC2-Manual-Stall-Guard",
                )
                stall_guard.start()

                if ts is not None:
                    def _spawn_rescue(_index: int) -> None:
                        if stop_event.is_set() or job_q.empty():
                            return
                        wid = int(sup_st.get("next_worker_id") or max_workers + 1)
                        sup_st["next_worker_id"] = wid + 1
                        t = threading.Thread(
                            target=worker_main,
                            args=(wid, None, 0.0),
                            daemon=True,
                            name=f"PC2-Rescue-{wid}",
                        )
                        sup_st.setdefault("threads", []).append(t)
                        t.start()

                    def _emit_rescue(evt: dict) -> None:
                        if evt.get("type") == "log" and evt.get("message"):
                            log(str(evt["message"]))

                    ts.supervise_until_idle(
                        sup_st,
                        spawn_fn=_spawn_rescue,
                        emit=_emit_rescue,
                    )
                else:
                    for t in threads:
                        t.join()
                stall_guard.join(timeout=2.0)
            else:
                ram_st: dict = {
                    "max_workers": max_workers,
                    "next_worker_id": 1,
                    "stop_event": stop_event,
                    "max_spawns": max(max_workers * 3, total + 2),
                    "_mem0": get_memory_stats(),
                }

                def work_left() -> bool:
                    with count_lock:
                        return done_count < total

                def queued_jobs() -> bool:
                    return not job_q.empty()

                ram_st["work_left_fn"] = work_left
                ram_st["queued_fn"] = queued_jobs
                ram_st["quit_live_fn"] = quit_registered_bots
                spawn_lock = threading.Lock()
                threads_started: list[threading.Thread] = []

                def spawn_fn(wid: int, retire_event: threading.Event, stagger_sec: float):
                    def _run():
                        worker_main(wid, retire_event, stagger_sec)
                    t = threading.Thread(target=_run, daemon=True, name=f"PC2-RAM-Worker-{wid}")
                    with spawn_lock:
                        threads_started.append(t)
                        sup_st.setdefault("threads", []).append(t)
                    t.start()
                    return t

                supervisor = threading.Thread(
                    target=supervise_ram_efficiency,
                    kwargs={
                        "st": ram_st,
                        "spawn_fn": spawn_fn,
                        "log": log,
                        "on_active_workers": set_active,
                    },
                    daemon=True,
                )
                supervisor.start()
                supervisor.join()
                if ts is not None and not stop_event.is_set() and not job_q.empty():
                    def _ram_spawn_rescue(_index: int) -> None:
                        if stop_event.is_set() or job_q.empty():
                            return
                        wid = int(sup_st.get("next_worker_id") or max_workers + 1)
                        sup_st["next_worker_id"] = wid + 1
                        t = threading.Thread(
                            target=worker_main,
                            args=(wid, None, 0.0),
                            daemon=True,
                            name=f"PC2-RAM-Rescue-{wid}",
                        )
                        sup_st.setdefault("threads", []).append(t)
                        t.start()

                    def _emit_ram_rescue(evt: dict) -> None:
                        if evt.get("type") == "log" and evt.get("message"):
                            log(str(evt["message"]))

                    ts.supervise_until_idle(
                        sup_st,
                        spawn_fn=_ram_spawn_rescue,
                        emit=_emit_ram_rescue,
                    )

            if stop_event.is_set():
                quit_registered_bots()
            for t in list(sup_st.get("threads") or []):
                if getattr(t, "is_alive", lambda: False)():
                    t.join(timeout=20)
            leftover = [
                (i, row)
                for i, row in runnable
                if _quote_id_from_row(row) not in recorded_quote_ids
            ]
            if leftover:
                reason = (
                    "Stopped by operator while row in progress"
                    if stop_event.is_set()
                    else "Worker stalled — row never finished (empty queue, no result)"
                )
                log(f"FS-B36: recording {len(leftover)} unfinished row(s) as FAIL")
                for i, row in leftover:
                    record_result(
                        _unfinished_fail_rec(i, row, reason),
                        writer_ref["writer"],
                        writer_ref["handle"],
                    )

            bump_progress(done_count)
            incomplete = done_count < total
            log("=" * 60)
            dup_warn_count = apply_batch_loan_id_duplicate_warnings(Path(out_path))
            if dup_warn_count:
                log(
                    f"QoL-N24: {dup_warn_count} row(s) share loan IDs across quotes "
                    "— review Complete CSV notes"
                )
            if stop_event.is_set():
                log("End-of-run loan ID sweep skipped — Stop was pressed.")
            elif not os.environ.get("NC_SKIP_POST_RUN_LOAN_BACKFILL", "").strip():
                try:
                    from recover_verified_loan_ids import recover_verified_loan_ids_post_run

                    input_snap = Path(run_dir) / "input_snapshot.csv"
                    backfill = recover_verified_loan_ids_post_run(
                        Path(out_path),
                        input_path=input_snap if input_snap.is_file() else Path(csv_path),
                        email=email,
                        password=password,
                        privatecompany2_store=privatecompany2_store,
                        headless=headless,
                        log=log,
                    )
                    if int(backfill.get("found") or 0) > 0:
                        dup_after = apply_batch_loan_id_duplicate_warnings(Path(out_path))
                        if dup_after:
                            log(
                                f"QoL-N24: {dup_after} row(s) share loan IDs after backfill "
                                "— review Complete CSV notes"
                            )
                except Exception as exc:
                    log(f"End-of-run loan ID sweep skipped: {exc}")
            missing_loan_display = incomplete_count
            if not os.environ.get("NC_SKIP_POST_RUN_LOAN_BACKFILL", "").strip():
                try:
                    from recover_verified_loan_ids import count_missing_loan_ids

                    missing_loan_display = count_missing_loan_ids(_read_result_rows(Path(out_path)))
                except Exception:
                    pass
            log(f"Finished. Results saved to {out_path}")
            log(
                f"Success: {success_count} | Fail: {fail_count} | "
                f"Missing loan ID: {missing_loan_display}"
            )
            open_complete = auto_open_complete and not incomplete and fail_count == 0
            published_path = publish_complete_results(
                Path(csv_path),
                Path(out_path),
                incomplete=incomplete,
                auto_open=open_complete,
            )
            log(f"Published: {published_path.name}")
            published_rows = _read_result_rows(published_path)
            rerun_eligible_count = len(_rerun_failure_rows(published_rows))
            fixes_path = publish_fixes_workbook(
                Path(csv_path),
                published_path,
                auto_open=(fail_count > 0 or alert_count > 0) and not incomplete,
                input_csv_path=Path(csv_path),
                include_rerun_input=rerun_eligible_count > 0,
                sales_log_path=resolve_master_sales_log_path(),
            )
            if fixes_path:
                fix_parts: list[str] = []
                if fail_count:
                    fix_parts.append(f"{fail_count} failure(s)")
                if email_alert_count:
                    fix_parts.append(f"{email_alert_count} email alert(s)")
                if loan_id_alert_count:
                    fix_parts.append(f"{loan_id_alert_count} loan ID alert(s)")
                log(f"Fixes workbook: {fixes_path.name} ({', '.join(fix_parts)})")
    except Exception as exc:
        incomplete = True
        log(f"✗ Bot fatal error: {exc}")
        traceback.print_exc()
        try:
            published_path = publish_complete_results(
                Path(csv_path), Path(out_path), incomplete=True, auto_open=False
            )
        except Exception:
            pass
    finally:
        if bots_clear:
            bots_clear()

    stopped = stop_event.is_set()
    return {
        "success_count": success_count,
        "fail_count": fail_count,
        "incomplete_count": incomplete_count,
        "done_count": done_count,
        "stopped": stopped,
        "incomplete": incomplete,
        "published_path": str(published_path) if published_path else None,
        "fixes_path": str(fixes_path) if fixes_path else None,
        "run_dir": run_dir,
        "out_path": out_path,
    }
