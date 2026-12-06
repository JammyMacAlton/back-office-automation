"""
Auth Cron — Command Center adapter.

Manual: shared job queue with fixed worker count.
RAM Efficiency: shared queue + RAM-aware autoscale.
Never launches source/app.py.
"""

from __future__ import annotations

import queue
import sys
import threading
import time
import uuid
from multiprocessing import Event, Process, Queue
from pathlib import Path
from typing import Any

_BOT_ROOT = Path(__file__).resolve().parent
_SOURCE = _BOT_ROOT / "source"
_HUB_ROOT = _BOT_ROOT.parent.parent
if str(_HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(_HUB_ROOT))

from command_center.bot_runner import run_worker  # noqa: E402
from command_center.isolated_import import load_bot_chain  # noqa: E402
from command_center import ram_efficiency as ram  # noqa: E402
from command_center import queue_supervision as qs  # noqa: E402
from command_center.csv_write import snapshot_input_csv, write_results_with_retry  # noqa: E402
from command_center.email_report import (  # noqa: E402
    resolve_email_config,
    emit_email_send_logs,
    sms_footer_for_email,
    write_email_sidecar,
)

_chain = load_bot_chain(
    _SOURCE,
    ["auth_core", "twilio_notify", "email_notify"],
    "auth_cron",
)
_core = _chain["auth_core"]
_twilio = _chain["twilio_notify"]
_email = _chain["email_notify"]

STAGGER_SECONDS = ram.STAGGER_SECONDS
BOT_ID = "auth-cron"
_RESULT_ID_KEYS = ("quote_id", "QuoteId", "Quote ID")


def _completed_output_name(csv_path: Path) -> str:
    return f"{csv_path.stem}_COMPLETE_AUTH.csv"


class BotAdapter:
    def __init__(self) -> None:
        self._root = _BOT_ROOT
        self._jobs: dict[str, dict[str, Any]] = {}

    def get_info(self) -> dict:
        return {
            "id": BOT_ID,
            "name": "Auth Cron",
            "capabilities": [
                "privatecompany1_auth_cron",
                "csv_quote_policy_amount_input",
                "credit_card",
                "paper_check",
                "add_payment",
                "ram_efficiency_workers",
                "allow_recent_payment_apply",
            ],
        }

    def ensure_input_template(self) -> str:
        path = self._root / "input_template.csv"
        _core.generate_template_csv(path)
        return str(path)

    def validate(self, job: dict) -> list[str]:
        errors: list[str] = []
        csv_path = job.get("csv_path")
        if not csv_path:
            errors.append("Quote ID + Policy No + Amount CSV is required.")
        elif not Path(csv_path).is_file():
            errors.append(f"CSV not found: {csv_path}")
        else:
            try:
                rows = _core.read_authorizations(Path(csv_path))
                if not rows:
                    errors.append("CSV has no authorization rows to process.")
                else:
                    over = _core.find_over_ceiling_rows(rows)
                    cap_err = _core.format_amount_ceiling_validate_error(over)
                    if cap_err:
                        errors.append(cap_err)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

        try:
            workers = int(job.get("worker_count", 4))
            if not (1 <= workers <= 12):
                errors.append("Workers must be between 1 and 12.")
        except (TypeError, ValueError):
            errors.append("Workers must be a whole number.")

        mode_err = ram.validate_worker_mode(job)
        if mode_err:
            errors.append(mode_err)

        payment_type = str(job.get("payment_type") or _core.DEFAULT_PAYMENT_TYPE).strip()
        if payment_type and payment_type not in _core.PAYMENT_TYPE_OPTIONS:
            errors.append(
                "Payment Type must be one of: "
                + ", ".join(o for o in _core.PAYMENT_TYPE_OPTIONS if o)
            )

        method_source = str(
            job.get("method_source") or _core.DEFAULT_METHOD_SOURCE
        ).strip()
        if method_source not in _core.METHOD_SOURCE_OPTIONS:
            errors.append("Method Source must be Credit Card or Paper Check.")

        try:
            username, password = _core.load_config(_core.DEFAULT_CONFIG)
            if not username or not password:
                errors.append(
                    f"Set [login] username/password in {_core.DEFAULT_CONFIG}"
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
        return errors

    def preview_input(self, csv_path: str) -> dict:
        from command_center.input_preview import err_preview, ok_preview

        path = Path(csv_path)
        if not path.is_file():
            return err_preview(f"CSV not found: {csv_path}")
        try:
            rows = _core.read_authorizations(path)
            if not rows:
                return err_preview("CSV has no authorization rows to process.")
            over = _core.find_over_ceiling_rows(rows)
            cap_err = _core.format_amount_ceiling_validate_error(over)
            if cap_err:
                return err_preview(cap_err)
            return ok_preview(len(rows))
        except Exception as exc:  # noqa: BLE001
            return err_preview(str(exc))

    def start(self, job: dict, event_queue) -> str:
        errors = self.validate(job)
        if errors:
            raise ValueError("; ".join(errors))

        from command_center.twilio_notify import maybe_send_start_sms
        maybe_send_start_sms(job, title=self.get_info()["name"], caller_file=__file__)

        mode = str(job.get("worker_mode") or "manual").strip().lower()
        if mode == "ram_efficiency":
            return self._start_ram_efficiency(job, event_queue)
        return self._start_manual(job, event_queue)

    def _payment_opts(self, job: dict) -> tuple[str, str]:
        payment_type = str(
            job.get("payment_type") or _core.DEFAULT_PAYMENT_TYPE
        ).strip() or _core.DEFAULT_PAYMENT_TYPE
        method_source = str(
            job.get("method_source") or _core.DEFAULT_METHOD_SOURCE
        ).strip() or _core.DEFAULT_METHOD_SOURCE
        return payment_type, method_source

    def _recent_apply_opt(self, job: dict) -> bool:
        return bool(job.get("allow_recent_payment_apply", False))

    def _run_opts_suffix(self, allow_recent: bool) -> str:
        if allow_recent:
            return "; allow recent apply ON"
        return ""

    def _build_ram_kwargs(self, wid, job_queue, retire_event, st):
        return {
            "worker_id": wid,
            "job_queue": job_queue,
            "config_path": st["config_path"],
            "headless": st["headless"],
            "runs_dir": str(st["runs_dir"]),
            "step_delay_seconds": st["step_delay"],
            "payment_type": st["payment_type"],
            "method_source": st["method_source"],
            "allow_recent_payment_apply": st.get("allow_recent_payment_apply", False),
            "retire_event": retire_event,
        }

    def _start_manual(self, job: dict, event_queue) -> str:
        csv_path = Path(job["csv_path"]).resolve()
        rows = _core.read_authorizations(csv_path)
        worker_total = max(1, min(int(job.get("worker_count", 4)), len(rows)))
        headless = bool(job.get("headless", False))
        step_delay = float(job.get("step_delay", 0) or 0)
        send_sms = bool(job.get("send_sms", True))
        send_email = bool(job.get("send_email", True))
        email_to_extra = (job.get("email_to_extra") or "").strip() or None
        payment_type, method_source = self._payment_opts(job)
        allow_recent = self._recent_apply_opt(job)
        output_dir = job.get("output_dir") or str(csv_path.parent)
        output_filename = _completed_output_name(csv_path)

        runs_dir = _SOURCE / "runs" / time.strftime("%Y%m%d_%H%M%S")
        runs_dir.mkdir(parents=True, exist_ok=True)
        snapshot_input_csv(csv_path, runs_dir)
        self._archive_prior_output(Path(output_dir), runs_dir, output_filename)

        stop_event = Event()
        raw_events: Queue = Queue()
        job_queue: Queue = Queue()
        config_path = str(_core.resolve_config_path(_core.DEFAULT_CONFIG))

        for row in rows:
            job_queue.put(row)

        processes = []
        for i in range(1, worker_total + 1):
            worker_kwargs = {
                "worker_id": i,
                "job_queue": job_queue,
                "config_path": config_path,
                "headless": headless,
                "runs_dir": str(runs_dir),
                "event_queue": raw_events,
                "stop_event": stop_event,
                "step_delay_seconds": step_delay,
                "payment_type": payment_type,
                "method_source": method_source,
                "allow_recent_payment_apply": allow_recent,
            }
            p = Process(
                target=run_worker, args=(str(_SOURCE), worker_kwargs), daemon=True
            )
            p.start()
            processes.append(p)
            if i < worker_total:
                time.sleep(STAGGER_SECONDS)

        job_id = uuid.uuid4().hex[:8]
        self._jobs[job_id] = {
            "mode": "manual",
            "processes": processes,
            "worker_slots": [],
            "job_queue": job_queue,
            "stop_event": stop_event,
            "user_stop": False,
            "raw_events": raw_events,
            "results": [],
            "total_jobs": len(rows),
            "raw_input_count": len(rows),
            "output_dir": output_dir,
            "output_filename": output_filename,
            "runs_dir": runs_dir,
            "headless": headless,
            "step_delay": step_delay,
            "config_path": config_path,
            "payment_type": payment_type,
            "method_source": method_source,
            "allow_recent_payment_apply": allow_recent,
            "run_worker_target": worker_total,
            "started_at": time.monotonic(),
            "notify_workers": len(processes),
            "send_sms": send_sms,
            "send_email": send_email,
            "email_to_extra": email_to_extra,
            "state": "running",
            "message": (
                f"Running — {len(rows)} row(s), {len(processes)} worker(s) "
                f"(shared queue); {payment_type} / {method_source}"
                f"{self._run_opts_suffix(allow_recent)}; "
                f"output {output_filename}"
            ),
        }
        qs.init_supervision_fields(
            self._jobs[job_id],
            items=rows,
            worker_target=worker_total,
            id_keys=_RESULT_ID_KEYS,
            queue_key="job_queue",
        )
        threading.Thread(
            target=self._supervise, args=(job_id, raw_events, event_queue), daemon=True
        ).start()
        return job_id

    def _start_ram_efficiency(self, job: dict, event_queue) -> str:
        csv_path = Path(job["csv_path"]).resolve()
        rows = _core.read_authorizations(csv_path)
        max_workers = max(1, min(int(job.get("worker_count", 12)), 12, len(rows)))
        headless = bool(job.get("headless", False))
        step_delay = float(job.get("step_delay", 0) or 0)
        send_sms = bool(job.get("send_sms", True))
        send_email = bool(job.get("send_email", True))
        email_to_extra = (job.get("email_to_extra") or "").strip() or None
        payment_type, method_source = self._payment_opts(job)
        allow_recent = self._recent_apply_opt(job)
        output_dir = job.get("output_dir") or str(csv_path.parent)
        output_filename = _completed_output_name(csv_path)

        runs_dir = _SOURCE / "runs" / time.strftime("%Y%m%d_%H%M%S")
        runs_dir.mkdir(parents=True, exist_ok=True)
        snapshot_input_csv(csv_path, runs_dir)
        self._archive_prior_output(Path(output_dir), runs_dir, output_filename)

        config_path = str(_core.resolve_config_path(_core.DEFAULT_CONFIG))
        job_id = uuid.uuid4().hex[:8]
        st = ram.init_ram_state(
            items=rows,
            max_workers=max_workers,
            output_dir=output_dir,
            output_filename=output_filename,
            runs_dir=runs_dir,
            config_path=config_path,
            headless=headless,
            step_delay=step_delay,
            send_sms=send_sms,
            send_email=send_email,
            email_to_extra=email_to_extra,
            message=(
                f"RAM Efficiency — {len(rows)} row(s), max {max_workers} worker(s); "
                f"{payment_type} / {method_source}"
                f"{self._run_opts_suffix(allow_recent)}; output {output_filename}"
            ),
            extra={
                "payment_type": payment_type,
                "method_source": method_source,
                "allow_recent_payment_apply": allow_recent,
            },
        )
        qs.init_supervision_fields(
            st,
            items=rows,
            worker_target=max_workers,
            id_keys=_RESULT_ID_KEYS,
            queue_key="job_queue",
        )
        st["initial_counters"] = self._counters(st)
        return ram.start_ram_job(
            jobs=self._jobs,
            job_id=job_id,
            st=st,
            bot_id=BOT_ID,
            source_dir=str(_SOURCE),
            event_queue=event_queue,
            build_kwargs=self._build_ram_kwargs,
            drain_once=self._drain_once,
            finish=self._finish,
        )

    def stop(self, job_id: str) -> None:
        st = self._jobs.get(job_id)
        if st:
            qs.mark_user_stop(st)

    def force_stop(self, job_id: str) -> None:
        st = self._jobs.get(job_id)
        if not st:
            return
        qs.mark_user_stop(st)
        st["finishing"] = True
        for p in st.get("processes") or []:
            if p.is_alive():
                p.terminate()
        time.sleep(0.6)
        for p in st.get("processes") or []:
            if p.is_alive():
                p.kill()
        from command_center.cleanup import emit_chrome_cleanup

        emit_chrome_cleanup(None)

    def status(self, job_id: str) -> dict:
        st = self._jobs.get(job_id)
        if not st:
            return {"state": "unknown", "counters": {}, "message": "unknown job_id"}
        return {
            "state": st["state"],
            "counters": self._counters(st),
            "message": st["message"],
        }

    def _archive_prior_output(
        self, output_dir: Path, runs_dir: Path, output_filename: str
    ) -> None:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        for name in (output_filename, "auth_cron_results.csv"):
            path = output_dir / name
            if path.is_file() and path.stat().st_size > 0:
                try:
                    path.replace(runs_dir / f"prior_{stamp}_{name}")
                except OSError:
                    pass

    def _counters(self, st: dict) -> dict:
        stats = _core.summarize_results(st["results"])
        attempted = len(st["results"])
        base = {
            "Total": st["total_jobs"],
            "Attempted": attempted,
            "Remaining": max(0, st["total_jobs"] - attempted),
            "Processed": stats.get("processed", 0),
            "Declined": stats.get("declined", 0),
            "Skipped": stats.get("skipped", 0),
            "Duplicate": stats.get("duplicate", 0),
            "Errors": stats.get("error", 0) + stats.get("auth_error", 0),
            "Not Confirmed": stats.get("not_confirmed", 0),
        }
        raw = st.get("raw_input_count")
        if raw is not None:
            base = {"Input rows": int(raw), **base}
        return ram.ram_worker_counters(st, base)

    def _spawn_worker(self, st: dict, worker_id: int, *, stagger: bool = False) -> None:
        worker_kwargs = {
            "worker_id": worker_id,
            "job_queue": st["job_queue"],
            "config_path": st["config_path"],
            "headless": st.get("headless", False),
            "runs_dir": str(st["runs_dir"]),
            "event_queue": st.get("raw_events"),
            "stop_event": st["stop_event"],
            "step_delay_seconds": float(st.get("step_delay") or 0),
            "payment_type": st.get("payment_type") or _core.DEFAULT_PAYMENT_TYPE,
            "method_source": st.get("method_source") or _core.DEFAULT_METHOD_SOURCE,
            "allow_recent_payment_apply": st.get("allow_recent_payment_apply", False),
        }
        if st.get("mode") == "ram_efficiency":
            slot = st.setdefault("worker_slots", [])
            while len(slot) < worker_id:
                slot.append(None)
            retire_event = Event()
            slot[worker_id - 1] = {"retire_event": retire_event}
            worker_kwargs["retire_event"] = retire_event
        p = Process(target=run_worker, args=(str(_SOURCE), worker_kwargs), daemon=True)
        p.start()
        st.setdefault("processes", []).append(p)
        if stagger:
            time.sleep(STAGGER_SECONDS)

    def _signal_queue_workers_done(self, st: dict, emit) -> None:
        job_queue = st.get("job_queue")
        if job_queue is None:
            return
        worker_count = len(st.get("processes") or [])
        emit(
            {
                "type": "log",
                "message": (
                    f"All {len(st['results'])}/{st['total_jobs']} rows done — "
                    "closing workers."
                ),
            }
        )
        for _ in range(worker_count + 2):
            try:
                job_queue.put(None)
            except Exception:
                pass

    def _supervise(self, job_id: str, raw_events, event_queue) -> None:
        st = self._jobs[job_id]

        def emit(evt: dict) -> None:
            evt["bot_id"] = BOT_ID
            evt["job_id"] = job_id
            event_queue.put(evt)

        emit({"type": "started", "message": st["message"], "counters": self._counters(st)})

        def drain() -> bool:
            return self._drain_once(st, raw_events, emit)

        def finish() -> None:
            self._finish(st, emit)

        def spawn_rescue() -> bool:
            return qs.try_spawn_rescue_wave(
                st,
                lambda wid: self._spawn_worker(st, wid, stagger=True),
                emit=emit,
            )

        qs.supervise_with_winddown(
            st,
            drain_once=drain,
            finish=finish,
            spawn_rescue=spawn_rescue,
            emit=emit,
            force_after_sec=45.0,
        )

    def _drain_once(self, st: dict, raw_events, emit) -> bool:
        drained = False
        while True:
            try:
                raw = raw_events.get_nowait()
            except queue.Empty:
                break
            drained = True
            self._handle_raw(st, raw, emit)
        return drained

    def _handle_raw(self, st: dict, ev: dict, emit) -> None:
        etype = ev.get("type")
        wid = ev.get("worker_id")
        if etype == "worker_started":
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": "running",
                    "quote_id": None,
                    "message": (
                        "Worker started"
                        + (f" ({ev.get('total', 0)} rows)" if ev.get("total") else " (queue)")
                    ),
                }
            )
        elif etype == "task_claimed":
            iid = qs.item_id_from_event(ev, _RESULT_ID_KEYS)
            st.setdefault("worker_in_flight", {})[wid] = iid
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": "running",
                    "quote_id": iid or None,
                    "message": f"Working on {iid}" if iid else "Working…",
                }
            )
        elif etype == "task_release":
            iid = qs.item_id_from_event(ev, _RESULT_ID_KEYS)
            st.setdefault("worker_in_flight", {})[wid] = ""
            if qs.requeue_item(st, iid, reason="released"):
                emit({"type": "log", "worker_id": wid, "message": f"Re-queued {iid}"})
        elif etype == "result":
            result = ev.get("result", {})
            st.setdefault("worker_in_flight", {})[wid] = ""
            st["results"].append(result)
            try:
                out_path = Path(st["output_dir"]) / st["output_filename"]
                write_results_with_retry(_core, st["results"], out_path)
            except OSError:
                pass
            counters = self._counters(st)
            emit({"type": "counters", "counters": counters})
            quote_id = result.get("quote_id", "")
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": "running",
                    "quote_id": quote_id,
                    "message": (
                        f"{result.get('status', '')}: {result.get('message', '')}"
                    ),
                }
            )
            emit({"type": "result_row", "row": result, "counters": counters})
        elif etype in ("worker_done", "worker_stopped", "worker_error"):
            if etype == "worker_error":
                qs.handle_worker_error(st, ev, _RESULT_ID_KEYS)
            else:
                st.setdefault("worker_in_flight", {})[wid] = ""
            state_label = {
                "worker_done": "done",
                "worker_stopped": "stopped",
                "worker_error": "error",
            }[etype]
            msg = ev.get("error", "")
            if ev.get("retired"):
                msg = msg or "Retired for RAM Efficiency"
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": state_label,
                    "quote_id": None,
                    "message": msg,
                }
            )

    def _finish(self, st: dict, emit) -> None:
        stopped = qs.user_requested_stop(st)
        st["state"] = "stopped" if stopped else "done"
        attempted = len(st["results"])
        missing = max(0, st["total_jobs"] - attempted)
        out_path = Path(st["output_dir"]) / st["output_filename"]
        saved_path: Path | None = None
        write_err = ""
        try:
            write_results_with_retry(
                _core, st["results"], out_path,
                bot_folder="Auth Cron",
                runs_dir=st.get("runs_dir"),
            )
            saved_path = out_path
        except Exception as exc:  # noqa: BLE001
            write_err = str(exc)
            emit(
                {
                    "type": "log",
                    "message": (
                        f"Could not write COMPLETE file (close it in Excel if open): {exc}"
                    ),
                }
            )
        stats = _core.summarize_results(st["results"])
        msg = (
            f"Finished — {attempted}/{st['total_jobs']} attempted. "
            f"Processed {stats.get('processed', 0)}, "
            f"Declined {stats.get('declined', 0)}, "
            f"Skipped {stats.get('skipped', 0)}, "
            f"Duplicate {stats.get('duplicate', 0)}, "
            f"Errors {stats.get('error', 0) + stats.get('auth_error', 0)}, "
            f"Not Confirmed {stats.get('not_confirmed', 0)}"
        )
        if missing and not stopped:
            msg += (
                f" ({missing} never attempted — re-run remaining rows "
                "or lower worker count)"
            )
        if saved_path is not None:
            msg += f". Saved: {saved_path.name}"
        else:
            msg += f". COMPLETE write failed: {write_err or 'unknown error'}"

        email_sms_footer = "Email skipped"
        run_folder = Path(st.get("output_dir") or "") if st.get("output_dir") else None
        if saved_path is not None:
            run_folder = Path(saved_path).parent

        if (
            st.get("send_email", True)
            and not stopped
            and st["results"]
            and saved_path is not None
        ):
            try:
                elapsed = max(
                    0.0,
                    time.monotonic()
                    - float(st.get("started_at") or time.monotonic()),
                )
                workers = int(st.get("notify_workers") or st.get("max_workers") or 1)
                if st.get("mode") == "ram_efficiency":
                    workers = max(workers, int(st.get("spawn_count") or 1))
                sent_to = _email.send_results_email(
                    saved_path,
                    st["results"],
                    elapsed,
                    workers,
                    config_path=resolve_email_config(
                        _core.resolve_config_path(_core.DEFAULT_CONFIG)
                    ),
                    extra_recipients=st.get("email_to_extra"),
                )
                msg += ". Email sent."
                emit_email_send_logs(emit, sent_to)
                email_sms_footer = sms_footer_for_email(sent_to, status="sent")
                sidecar = "sent"
                if isinstance(sent_to, dict) and sent_to.get("attached") is False:
                    sidecar = "sent (no attachment)"
                write_email_sidecar(run_folder, sidecar)
            except Exception as exc:  # noqa: BLE001
                emit({"type": "log", "message": f"Results email failed: {exc}"})
                msg += f". Email FAILED: {exc}"
                email_sms_footer = sms_footer_for_email(None, status="failed")
                if not write_email_sidecar(run_folder, f"failed: {exc}"):
                    emit({
                        "type": "log",
                        "message": "Email failure not recorded to disk "
                                   f"(no run folder at {run_folder}).",
                    })
        elif not st.get("send_email", True) and not stopped:
            emit({"type": "log", "message": "Results email skipped (toggle off)."})
            email_sms_footer = sms_footer_for_email(None, status="skipped")
            write_email_sidecar(run_folder, "skipped")
        elif not stopped:
            write_email_sidecar(run_folder, "skipped")

        if st.get("send_sms", True) and not stopped and st["results"]:
            try:
                elapsed = max(
                    0.0,
                    time.monotonic()
                    - float(st.get("started_at") or time.monotonic()),
                )
                workers = int(st.get("notify_workers") or st.get("max_workers") or 1)
                if st.get("mode") == "ram_efficiency":
                    workers = max(workers, int(st.get("spawn_count") or 1))
                cfg = _core.resolve_config_path(_core.DEFAULT_CONFIG)
                try:
                    sids = _twilio.send_completion_sms(
                        st["results"],
                        elapsed,
                        workers,
                        config_path=cfg,
                        extra_footer=email_sms_footer,
                    )
                except TypeError:
                    sids = _twilio.send_completion_sms(
                        st["results"],
                        elapsed,
                        workers,
                        config_path=cfg,
                    )
                msg += f". SMS sent ({len(sids)})."
                emit(
                    {
                        "type": "log",
                        "message": f"Twilio SMS sent to {len(sids)} recipient(s).",
                    }
                )
            except Exception as exc:  # noqa: BLE001
                emit({"type": "log", "message": f"Twilio SMS failed: {exc}"})
        elif not st.get("send_sms", True) and not stopped:
            emit({"type": "log", "message": "Twilio SMS skipped (toggle off)."})

        st["message"] = msg
        from command_center.cleanup import emit_chrome_cleanup

        emit_chrome_cleanup(emit)
        emit(
            {
                "type": "done",
                "stopped": stopped,
                "counters": self._counters(st),
                "message": msg,
                "output_path": str(saved_path) if saved_path is not None else str(out_path),
            }
        )


adapter = BotAdapter()
