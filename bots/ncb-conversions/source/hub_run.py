"""Headless runner for Command Center — PrivateCompany2 Combined Conversion 8.10."""

from __future__ import annotations

import os
import threading
import time
from configparser import ConfigParser
from pathlib import Path
from typing import Callable

from command_center import twilio_notify as _twilio  # noqa: E402
from command_center.cleanup import emit_chrome_cleanup  # noqa: E402
from conversion_runner import run_conversion as run_conversion_core
from privatecompany2_combined_conversion import (
    detect_mode,
    find_config_path,
    normalize_input_columns,
    validate_headers,
)
from qol_helpers import read_conversion_input_csv


def load_credentials(config_path: Path | None = None) -> tuple[str, str]:
    path = Path(config_path) if config_path else None
    if path is None or not path.is_file():
        found = find_config_path()
        path = Path(found) if found else None
    if path is None or not path.is_file():
        raise FileNotFoundError("config.txt with [CREDENTIALS] email/password not found")
    cfg = ConfigParser()
    cfg.read(path, encoding="utf-8")
    email = cfg.get("CREDENTIALS", "email", fallback="").strip()
    password = cfg.get("CREDENTIALS", "password", fallback="").strip()
    if not email or not password:
        raise ValueError("Set [CREDENTIALS] email and password in config.txt")
    return email, password


def validate_csv(csv_path: Path) -> list[str]:
    errors: list[str] = []
    if not csv_path.is_file():
        return [f"CSV not found: {csv_path}"]
    try:
        df, _enc = read_conversion_input_csv(csv_path)
    except Exception as exc:  # noqa: BLE001
        return [str(exc)]
    if df.empty:
        return ["CSV has no data rows"]
    df = normalize_input_columns(df)
    try:
        mode = detect_mode(list(df.columns))
    except Exception as exc:  # noqa: BLE001
        return [f"Could not detect CSV mode: {exc}"]
    errors.extend(validate_headers(df, mode))
    return errors


def _quit_live_bots(live_bots: list | None) -> None:
    if not live_bots:
        return
    for bot in list(live_bots):
        driver = getattr(bot, "driver", None)
        if driver is None:
            continue
        try:
            driver.quit()
        except Exception:
            pass
    live_bots.clear()


def _counters(
    total: int,
    done: int,
    success: int,
    failed: int,
    workers: int,
    *,
    missing_loan_id: int = 0,
) -> dict:
    return {
        "Input rows": total,
        "Total": total,
        "Attempted": done,
        "Remaining": max(0, total - done),
        "Success": success,
        "Failed": failed,
        "Missing loan ID": missing_loan_id,
        "Workers": workers,
    }


def run_conversion(
    csv_path: Path,
    config_path: Path,
    worker_count: int,
    headless: bool,
    output_dir: Path,
    event_emit: Callable[[dict], None],
    stop_event: threading.Event,
    *,
    worker_mode: str = "manual",
    low_resource: bool = False,
    send_sms: bool = True,
    step_delay: float = 1.5,
    live_bots: list | None = None,
    privatecompany2_store: str = "",
) -> Path:
    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay or 0))
    if privatecompany2_store:
        os.environ["PRIVATECOMPANY2_STORE"] = str(privatecompany2_store).strip()
    email, password = load_credentials(config_path)
    df, input_encoding = read_conversion_input_csv(csv_path)
    if input_encoding not in ("utf-8-sig", "utf-8"):
        event_emit(
            {
                "type": "log",
                "message": (
                    f"Input CSV decoded as {input_encoding}; "
                    "UTF-8 comma-delimited CSV is recommended for reruns."
                ),
            }
        )
    df = normalize_input_columns(df)
    mode = detect_mode(list(df.columns))
    total = len(df)
    workers = max(1, min(12, int(worker_count or 1), total if total else 1))
    worker_mode = str(worker_mode or "manual").strip().lower()
    if worker_mode not in ("manual", "ram_efficiency"):
        worker_mode = "manual"

    csv_for_run = csv_path
    if output_dir.resolve() != csv_path.parent.resolve():
        csv_for_run = output_dir / csv_path.name
        if not csv_for_run.is_file():
            import shutil

            shutil.copy2(csv_path, csv_for_run)

    state = {
        "success": 0,
        "fail": 0,
        "incomplete": 0,
        "done": 0,
        "workers": workers,
        "started_at": time.monotonic(),
        "vin_exists": 0,
        "rows": [],
    }

    try:
        from step_emit import StepEmitWriter

        steps = StepEmitWriter(output_dir)
        steps.write("RUN", f"START mode={mode} rows={total} workers={workers}")
    except Exception:
        steps = None

    def log(msg: str) -> None:
        event_emit({"type": "log", "message": str(msg)})
        if steps is not None:
            steps.write("LOG", msg)

    # Mirror the live PrivateCompany2Bot objects out to the adapter so Stop can quit their
    # drivers. Workers run as threads, which cannot be terminated.
    def register_bots(bots: list) -> None:
        if live_bots is not None:
            live_bots[:] = list(bots)

    def clear_bots() -> None:
        if live_bots is not None:
            live_bots.clear()

    def on_progress(
        done: int,
        row_total: int,
        success: int,
        failed: int,
        missing_loan_id: int = 0,
    ) -> None:
        state["done"] = done
        state["success"] = success
        state["fail"] = failed
        state["incomplete"] = missing_loan_id
        if steps is not None:
            steps.write(
                "PROGRESS",
                f"{done}/{row_total} done",
                done=done,
                row_total=row_total,
                success=success,
                failed=failed,
                missing_loan_id=missing_loan_id,
            )
        event_emit(
            {
                "type": "counters",
                "counters": _counters(
                    row_total,
                    done,
                    state["success"],
                    state["fail"],
                    state["workers"],
                    missing_loan_id=missing_loan_id,
                ),
            }
        )

    def on_eta(line: str) -> None:
        if line:
            event_emit({"type": "log", "message": line})

    def on_ram_strip(line: str) -> None:
        if line:
            event_emit({"type": "log", "message": line})

    def on_worker_count(n: int) -> None:
        state["workers"] = max(1, int(n))
        event_emit(
            {
                "type": "counters",
                "counters": _counters(
                    total,
                    state["done"],
                    state["success"],
                    state["fail"],
                    state["workers"],
                    missing_loan_id=int(state.get("incomplete") or 0),
                ),
            }
        )

    def on_result(rec: dict) -> None:
        state["rows"].append(dict(rec))
        if steps is not None:
            err = str(rec.get("error_type", "") or "").strip()
            steps.write(
                "RESULT",
                str(rec.get("message") or rec.get("status") or ""),
                quote_id=str(rec.get("quote_id") or rec.get("QuoteId") or ""),
                ok=not err,
                error_type=err,
                loan_id=str(rec.get("loan_id") or ""),
            )
        if str(rec.get("error_type", "")).strip().lower() in ("vin error", "vin already exists"):
            state["vin_exists"] = int(state.get("vin_exists") or 0) + 1
        counters = _counters(
            total,
            state["done"],
            state["success"],
            state["fail"],
            state["workers"],
            missing_loan_id=int(state.get("incomplete") or 0),
        )
        counters["VIN Exists"] = int(state.get("vin_exists") or 0)
        event_emit({"type": "result_row", "row": rec, "counters": counters})

    event_emit(
        {
            "type": "started",
            "message": (
                f"Running — {total} row(s), {workers} worker(s), "
                f"mode={mode}, worker_mode={worker_mode}"
            ),
        }
    )
    event_emit(
        {
            "type": "counters",
            "counters": _counters(total, 0, 0, 0, workers, missing_loan_id=0),
        }
    )

    result = run_conversion_core(
        df,
        email,
        password,
        headless=headless,
        mode=mode,
        csv_path=str(csv_for_run),
        worker_mode=worker_mode,
        max_workers=workers,
        low_resource=low_resource,
        app_ref=None,
        log=log,
        on_progress=on_progress,
        on_eta=on_eta,
        on_ram_strip=on_ram_strip,
        on_worker_count=on_worker_count,
        on_result=on_result,
        stop_event=stop_event,
        bots_register=register_bots,
        bots_clear=clear_bots,
        auto_open_complete=False,
        privatecompany2_store=privatecompany2_store,
    )

    success = int(result.get("success_count") or 0)
    fail = int(result.get("fail_count") or 0)
    missing_loan = int(result.get("incomplete_count") or 0)
    done = int(result.get("done_count") or 0)
    stopped = bool(result.get("stopped")) or stop_event.is_set()
    incomplete = bool(result.get("incomplete"))
    published = result.get("published_path")
    fixes_published = result.get("fixes_path")
    out_path = Path(published) if published else Path(result.get("out_path") or csv_for_run)
    try:
        from command_center.shared_results import mirror_run

        mirror_run(
            out_path,
            "NEW CONVERSION BOT",
            runs_dir=result.get("run_dir"),
        )
    except Exception:
        pass

    suffix = " (incomplete)" if incomplete else ""
    msg = (
        f"Finished{suffix} — {done}/{total} attempted. "
        f"Success {success}, Failed {fail}, Missing loan ID {missing_loan}. "
        f"Saved: {out_path.name}"
    )
    if fixes_published:
        fixes_name = Path(fixes_published).name
        msg += f". Fixes: {fixes_name}"
        log(f"Fixes workbook: {fixes_name} ({fail} row(s))")

    if send_sms and not stopped and done > 0:
        try:
            elapsed = max(0.0, time.monotonic() - float(state.get("started_at") or time.monotonic()))
            sids = _twilio.send_completion_sms(
                list(state.get("rows") or []),
                elapsed,
                state["workers"],
                __file__,
                title="NEW CONVERSION BOT",
                config_path=config_path,
                stats_fn=lambda _rows: {
                    "total": total,
                    "success": success,
                    "failed": fail,
                    "vin_exists": int(state.get("vin_exists") or 0),
                },
            )
            msg += f". SMS sent ({len(sids)})."
            log(f"Twilio SMS sent to {len(sids)} recipient(s).")
        except Exception as exc:  # noqa: BLE001
            log(f"Twilio SMS failed: {exc}")
    elif not send_sms and not stopped:
        log("Twilio SMS skipped (toggle off).")

    _quit_live_bots(live_bots)
    emit_chrome_cleanup(event_emit)

    output_paths: dict[str, str] = {"complete": str(out_path)}
    if fixes_published:
        output_paths["fixes"] = str(fixes_published)

    event_emit(
        {
            "type": "done",
            "stopped": stopped,
            "message": msg,
            "output_path": str(out_path),
            "output_paths": output_paths,
            "counters": _counters(total, done, success, fail, state["workers"]),
        }
    )
    return out_path
