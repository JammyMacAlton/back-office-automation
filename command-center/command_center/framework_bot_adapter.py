"""
Shared Command Center adapter for payment_core/worker/twilio bot families.

Manual mode uses a shared job queue; RAM Efficiency uses ram_efficiency module.
"""

from __future__ import annotations

import queue
import shutil
import threading
import time
import uuid
from multiprocessing import Event, Process, Queue
from pathlib import Path
from typing import Any, Callable

from command_center.bot_runner import run_worker
from command_center import ram_efficiency as ram
from command_center import queue_supervision as qs
from command_center.csv_write import write_results_with_retry
from command_center.cleanup import emit_chrome_cleanup
from command_center.email_report import (
    emit_email_send_logs,
    resolve_email_config,
    sms_footer_for_email,
    write_email_sidecar,
)
from command_center.input_preview import err_preview, ok_preview
from command_center.twilio_notify import maybe_send_start_sms

STAGGER_SECONDS = ram.STAGGER_SECONDS


def _job_bool(job: dict, key: str, default: bool = False) -> bool:
    v = job.get(key, default)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _job_email_extra(job: dict) -> str | None:
    raw = (job.get("email_to_extra") or "").strip()
    return raw or None


class FrameworkBotAdapter:
    def __init__(
        self,
        *,
        bot_id: str,
        name: str,
        bot_root: Path,
        source_dir: Path,
        chain_modules: list[str],
        chain_namespace: str,
        capabilities: list[str],
        complete_suffix: str,
        item_label: str = "row(s)",
        result_id_keys: tuple[str, ...] = ("quote_id", "loan_id"),
        dedupe_composite_fields: tuple[str, ...] | None = None,
        duplicate_row_log: str | None = None,
        archive_names: tuple[str, ...] = ("payment_results.csv",),
        counter_builder: Callable[[dict, dict], dict] | None = None,
        finish_summary: Callable[[dict, dict], str] | None = None,
        template_generator: Callable[[Path], Path] | None = None,
        csv_required_msg: str = "CSV is required.",
        empty_csv_msg: str = "CSV has no rows to process.",
        config_missing_msg: str | None = None,
        retry_transient_errors: Callable[[str], bool] | None = None,
        result_callback: Callable[[dict, dict, Callable], None] | None = None,
    ) -> None:
        from command_center.isolated_import import load_bot_chain

        self.bot_id = bot_id
        self.name = name
        self._root = bot_root
        self._source = source_dir
        chain = load_bot_chain(source_dir, chain_modules, chain_namespace)
        self._core = chain["payment_core"]
        self._twilio = chain["twilio_notify"]
        self._email = chain["email_notify"]
        self.capabilities = capabilities
        self._complete_suffix = complete_suffix
        self._item_label = item_label
        self._result_id_keys = result_id_keys
        self._dedupe_composite_fields = dedupe_composite_fields
        self._duplicate_row_log = duplicate_row_log
        self._archive_names = archive_names
        self._counter_builder = counter_builder
        self._finish_summary = finish_summary
        self._template_generator = template_generator
        self._csv_required_msg = csv_required_msg
        self._empty_csv_msg = empty_csv_msg
        self._config_missing_msg = config_missing_msg or (
            f"Set [login] username/password in {self._core.DEFAULT_CONFIG}"
        )
        self._retry_transient_errors = retry_transient_errors
        self._result_callback = result_callback
        self._jobs: dict[str, dict[str, Any]] = {}

    def _worker_cap(self, job: dict) -> int:
        """Max workers allowed for this job. Fleet default 12 (visible Chrome)."""
        return 12

    def _apply_ram_fleet_cap(self, job: dict) -> bool:
        """Whether RAM Efficiency also clamps to RAM_EFFICIENCY_MAX_WORKERS (8)."""
        return True

    def _stagger_seconds(self, job: dict) -> float:
        return STAGGER_SECONDS

    def _completed_output_name(self, csv_path: Path) -> str:
        return f"{csv_path.stem}{self._complete_suffix}"

    def _csv_date_preview_lines(self, items: list) -> list[str]:
        preview_fn = getattr(self._core, "format_csv_date_sample", None)
        if not preview_fn:
            return []
        return preview_fn(items)

    def _emit_csv_date_preview(self, st: dict, emit) -> None:
        for line in st.get("csv_date_preview") or []:
            emit({"type": "log", "message": line})
        csv_path = st.get("csv_path")
        snapshot = st.get("csv_snapshot")
        if csv_path:
            emit({"type": "log", "message": f"Input CSV: {csv_path}"})
        if snapshot:
            emit({"type": "log", "message": f"CSV snapshot (audit): {snapshot}"})

    def _snapshot_input_csv(self, csv_path: Path, runs_dir: Path) -> Path:
        runs_dir.mkdir(parents=True, exist_ok=True)
        dest = runs_dir / "input_snapshot.csv"
        shutil.copy2(csv_path, dest)
        return dest

    def get_info(self) -> dict:
        return {"id": self.bot_id, "name": self.name, "capabilities": list(self.capabilities)}

    def ensure_input_template(self) -> str:
        path = self._root / "input_template.csv"
        if self._template_generator:
            self._template_generator(path)
        elif hasattr(self._core, "generate_template_csv"):
            self._core.generate_template_csv(path)
        elif not path.is_file():
            path.write_text("Quote ID,Amount,Pmt Date\n", encoding="utf-8")
        return str(path)

    def validate(self, job: dict) -> list[str]:
        errors: list[str] = []
        csv_path = job.get("csv_path")
        if not csv_path:
            errors.append(self._csv_required_msg)
        elif not Path(csv_path).is_file():
            errors.append(f"CSV not found: {csv_path}")
        else:
            try:
                rows = self._core.read_payments(Path(csv_path))
                if not rows:
                    errors.append(self._empty_csv_msg)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

        try:
            workers = int(job.get("worker_count", 4))
            cap = self._worker_cap(job)
            if not (1 <= workers <= cap):
                errors.append(f"Workers must be between 1 and {cap}.")
        except (TypeError, ValueError):
            errors.append("Workers must be a whole number.")

        mode_err = ram.validate_worker_mode(job)
        if mode_err:
            errors.append(mode_err)

        try:
            username, password = self._core.load_config(self._core.DEFAULT_CONFIG)
            if not username or not password:
                errors.append(self._config_missing_msg)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
        return errors

    def preview_input(self, csv_path: str) -> dict:
        path = Path(csv_path)
        if not path.is_file():
            return err_preview(f"CSV not found: {csv_path}")
        try:
            rows = self._core.read_payments(path)
            if not rows:
                return err_preview(self._empty_csv_msg)
            raw_count = len(rows)
            items = qs.dedupe_items(
                list(rows),
                self._result_id_keys,
                composite_fields=self._dedupe_composite_fields,
            )
            unique = len(items)
            return ok_preview(raw_count, unique_count=unique if unique != raw_count else None)
        except Exception as exc:  # noqa: BLE001
            return err_preview(str(exc))

    def scan_input(self, csv_path: str, *, manifest: dict | None = None) -> dict:
        from command_center.input_scan import merge_scan_results, scan_file

        m = manifest or {}
        shared = scan_file(
            Path(csv_path),
            bot_id=self.bot_id,
            bot_name=self.name,
            manifest=m,
        )
        bot_part: dict[str, Any] = {
            "ok": True,
            "row_count": 0,
            "warnings": [],
            "errors": [],
            "stats": {},
        }
        try:
            rows = self._core.read_payments(Path(csv_path))
            bot_part["row_count"] = len(rows)
            if not rows:
                bot_part["ok"] = False
                bot_part["errors"] = [self._empty_csv_msg]
        except Exception as exc:  # noqa: BLE001
            bot_part["ok"] = False
            bot_part["errors"] = [str(exc)]
        return merge_scan_results(shared, bot_part)

    def start(self, job: dict, event_queue) -> str:
        errors = self.validate(job)
        if errors:
            raise ValueError("; ".join(errors))
        mode = str(job.get("worker_mode") or "manual").strip().lower()
        if mode == "ram_efficiency":
            return self._start_ram_efficiency(job, event_queue)
        return self._start_manual(job, event_queue)

    def _config_path(self) -> str:
        return str(self._core.resolve_config_path(self._core.DEFAULT_CONFIG))

    def _send_start_sms(self, job: dict, rows_total: int | None = None) -> None:
        try:
            cfg = Path(self._config_path())
        except Exception:
            cfg = None
        try:
            maybe_send_start_sms(
                job,
                title=self.name,
                rows_total=rows_total,
                caller_file=__file__,
                config_path=cfg,
            )
        except Exception:
            pass

    def _extra_worker_kwargs(self, job: dict) -> dict:
        """Subclass hook — bool/select manifest inputs forwarded to scrape_worker."""
        return {}

    def _before_workers_spawn(
        self,
        job: dict,
        runs_dir: Path,
        config_path: str,
        items: list,
    ) -> None:
        """Optional hook after runs_dir exists, before worker processes start."""
        _ = (job, runs_dir, config_path, items)

    def _worker_kwargs_extras(self, job_or_st: dict) -> dict:
        if job_or_st.get("worker_extras") is not None:
            return dict(job_or_st.get("worker_extras") or {})
        if "csv_path" in job_or_st:
            return self._extra_worker_kwargs(job_or_st)
        return {}

    def _build_ram_kwargs(self, wid, job_queue, retire_event, st):
        kwargs = {
            "worker_id": wid,
            "job_queue": job_queue,
            "config_path": st["config_path"],
            "headless": st["headless"],
            "runs_dir": str(st["runs_dir"]),
            "step_delay_seconds": st["step_delay"],
            "retire_event": retire_event,
            "allow_same_day_apply": bool(st.get("allow_same_day_apply", False)),
        }
        kwargs.update(self._worker_kwargs_extras(st))
        return kwargs

    def _start_manual(self, job: dict, event_queue) -> str:
        csv_path = Path(job["csv_path"]).resolve()
        items = self._core.read_payments(csv_path)
        raw_count = len(items)
        items = qs.dedupe_items(
            items,
            self._result_id_keys,
            composite_fields=self._dedupe_composite_fields,
        )
        if len(items) < raw_count:
            dupes = raw_count - len(items)
            # logged after job dict exists via csv_date_preview / start message
        worker_total = max(
            1, min(int(job.get("worker_count", 4)), self._worker_cap(job), len(items))
        )
        headless = bool(job.get("headless", False))
        step_delay = float(job.get("step_delay", 0) or 0)
        send_sms = bool(job.get("send_sms", True))
        send_email = bool(job.get("send_email", True))
        email_to_extra = _job_email_extra(job)
        self._send_start_sms(job, rows_total=len(items))
        allow_same_day_apply = _job_bool(job, "allow_same_day_apply", False)
        worker_extras = self._extra_worker_kwargs(job)
        output_dir = job.get("output_dir") or str(csv_path.parent)
        output_filename = self._completed_output_name(csv_path)

        runs_dir = self._source / "runs" / time.strftime("%Y%m%d_%H%M%S")
        runs_dir.mkdir(parents=True, exist_ok=True)
        csv_snapshot = self._snapshot_input_csv(csv_path, runs_dir)
        self._archive_prior_output(Path(output_dir), runs_dir, output_filename)

        stop_event = Event()
        raw_events: Queue = Queue()
        job_queue: Queue = Queue()
        config_path = self._config_path()

        self._before_workers_spawn(job, runs_dir, config_path, items)

        for item in items:
            job_queue.put(item)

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
                "total_jobs": len(items),
                "allow_same_day_apply": bool(allow_same_day_apply),
            }
            worker_kwargs.update(worker_extras)
            p = Process(target=run_worker, args=(str(self._source), worker_kwargs), daemon=True)
            p.start()
            processes.append(p)
            if i < worker_total:
                time.sleep(self._stagger_seconds(job))

        job_id = uuid.uuid4().hex[:8]
        self._jobs[job_id] = {
            "mode": "manual",
            "processes": processes,
            "job_queue": job_queue,
            "raw_events": raw_events,
            "stop_event": stop_event,
            "user_stop": False,
            "results": [],
            "total_jobs": len(items),
            "raw_input_count": raw_count,
            "csv_path": str(csv_path),
            "csv_snapshot": str(csv_snapshot),
            "csv_date_preview": self._csv_date_preview_lines(items),
            "duplicate_rows_skipped": max(0, raw_count - len(items)),
            "output_dir": output_dir,
            "output_filename": output_filename,
            "runs_dir": runs_dir,
            "config_path": config_path,
            "headless": headless,
            "step_delay": step_delay,
            "started_at": time.monotonic(),
            "notify_workers": len(processes),
            "send_sms": send_sms,
            "send_email": send_email,
            "email_to_extra": email_to_extra,
            "allow_same_day_apply": allow_same_day_apply,
            "worker_extras": worker_extras,
            "run_analysis": _job_bool(job, "run_analysis", False),
            "run_note_scrape": _job_bool(job, "run_note_scrape", False),
            "state": "running",
            "message": (
                f"Running — {len(items)} {self._item_label}, {len(processes)} worker(s) "
                f"(shared queue); output {output_filename}"
                + ("; same-day apply allowed" if allow_same_day_apply else "")
                + (
                    "; History note scrape"
                    if _job_bool(job, "run_note_scrape", False)
                    else ""
                )
                + (
                    "; Analysis Mode"
                    if _job_bool(job, "run_analysis", False)
                    else ""
                )
            ),
        }
        if job.get("progress_stall_after_sec"):
            self._jobs[job_id]["progress_stall_after_sec"] = float(job["progress_stall_after_sec"])
        qs.init_supervision_fields(
            self._jobs[job_id],
            items=items,
            worker_target=len(processes),
            id_keys=self._result_id_keys,
            composite_fields=self._dedupe_composite_fields,
        )
        threading.Thread(
            target=self._supervise, args=(job_id, raw_events, event_queue), daemon=True
        ).start()
        return job_id

    def _start_ram_efficiency(self, job: dict, event_queue) -> str:
        csv_path = Path(job["csv_path"]).resolve()
        items = self._core.read_payments(csv_path)
        raw_count = len(items)
        items = qs.dedupe_items(
            items,
            self._result_id_keys,
            composite_fields=self._dedupe_composite_fields,
        )
        cap = self._worker_cap(job)
        max_workers = max(1, min(int(job.get("worker_count", cap)), cap, len(items)))
        if self._apply_ram_fleet_cap(job):
            max_workers = min(max_workers, ram.RAM_EFFICIENCY_MAX_WORKERS)
        headless = bool(job.get("headless", False))
        step_delay = float(job.get("step_delay", 0) or 0)
        send_sms = bool(job.get("send_sms", True))
        send_email = bool(job.get("send_email", True))
        email_to_extra = _job_email_extra(job)
        self._send_start_sms(job, rows_total=len(items))
        allow_same_day_apply = _job_bool(job, "allow_same_day_apply", False)
        worker_extras = self._extra_worker_kwargs(job)
        output_dir = job.get("output_dir") or str(csv_path.parent)
        output_filename = self._completed_output_name(csv_path)

        runs_dir = self._source / "runs" / time.strftime("%Y%m%d_%H%M%S")
        runs_dir.mkdir(parents=True, exist_ok=True)
        csv_snapshot = self._snapshot_input_csv(csv_path, runs_dir)
        self._archive_prior_output(Path(output_dir), runs_dir, output_filename)

        config_path = self._config_path()
        job_id = uuid.uuid4().hex[:8]
        st = ram.init_ram_state(
            items=items,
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
                f"RAM Efficiency — {len(items)} {self._item_label}, max {max_workers} worker(s); "
                f"output {output_filename}"
                + ("; same-day apply allowed" if allow_same_day_apply else "")
            ),
            extra={
                "csv_date_preview": self._csv_date_preview_lines(items),
                "csv_path": str(csv_path),
                "csv_snapshot": str(csv_snapshot),
                "raw_input_count": raw_count,
                "duplicate_rows_skipped": max(0, raw_count - len(items)),
                "headless": headless,
                "step_delay": step_delay,
                "config_path": config_path,
                "allow_same_day_apply": allow_same_day_apply,
                "worker_extras": worker_extras,
                "run_analysis": _job_bool(job, "run_analysis", False),
                "run_note_scrape": _job_bool(job, "run_note_scrape", False),
            },
        )
        if job.get("progress_stall_after_sec"):
            st["progress_stall_after_sec"] = float(job["progress_stall_after_sec"])
        qs.init_supervision_fields(
            st,
            items=items,
            worker_target=max_workers,
            id_keys=self._result_id_keys,
            composite_fields=self._dedupe_composite_fields,
        )
        st["initial_counters"] = self._counters(st)
        self._before_workers_spawn(job, runs_dir, config_path, items)

        def emit(evt: dict) -> None:
            evt["bot_id"] = self.bot_id
            evt["job_id"] = job_id
            event_queue.put(evt)

        def before_finish() -> bool:
            if not self._retry_transient_errors:
                return False

            def spawn_fn(count: int) -> int:
                spawned = 0
                for _ in range(count):
                    if ram.spawn_queue_worker(
                        st,
                        str(self._source),
                        st["_raw_events"],
                        self._build_ram_kwargs,
                    ):
                        spawned += 1
                return spawned

            return self._before_finish_retry(st, emit, spawn_fn=spawn_fn)

        return ram.start_ram_job(
            jobs=self._jobs,
            job_id=job_id,
            st=st,
            bot_id=self.bot_id,
            source_dir=str(self._source),
            event_queue=event_queue,
            build_kwargs=self._build_ram_kwargs,
            drain_once=self._drain_once,
            finish=self._finish,
            before_finish=before_finish if self._retry_transient_errors else None,
            stagger=self._stagger_seconds(job),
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
        qs.force_terminate_workers(st)

    def status(self, job_id: str) -> dict:
        st = self._jobs.get(job_id)
        if not st:
            return {"state": "unknown", "counters": {}, "message": "unknown job_id"}
        return {"state": st["state"], "counters": self._counters(st), "message": st["message"]}

    def _archive_prior_output(self, output_dir: Path, runs_dir: Path, output_filename: str) -> None:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        names = (output_filename, *self._archive_names)
        for name in names:
            path = output_dir / name
            if path.is_file() and path.stat().st_size > 0:
                try:
                    path.replace(runs_dir / f"prior_{stamp}_{name}")
                except OSError:
                    pass

    def _counters(self, st: dict) -> dict:
        stats = self._core.summarize_results(st["results"])
        if self._counter_builder:
            base = self._counter_builder(st, stats)
        else:
            base = {
                "Total": st["total_jobs"],
                "Attempted": int(st.get("queue_items_completed") or len(st["results"])),
                "Remaining": max(
                    0,
                    st["total_jobs"] - int(st.get("queue_items_completed") or len(st["results"])),
                ),
                "Applied": stats.get("success", 0),
                "Failures": stats.get("failure", 0),
                "Errors": stats.get("error", 0),
            }
        base = ram.ram_worker_counters(st, base)
        raw = st.get("raw_input_count")
        if raw is not None:
            base = {"Input rows": int(raw), **base}
        return base

    def _result_id(self, result: dict) -> str:
        return qs.item_row_id(
            result,
            self._result_id_keys,
            composite_fields=self._dedupe_composite_fields,
        )

    def _format_result_for_ui(self, result: dict) -> dict:
        """Optional hook — format result rows before streaming to the UI."""
        return result

    def _spawn_worker(self, st: dict, worker_id: int, *, stagger: bool = False) -> None:
        config_path = st.get("config_path") or self._config_path()
        raw_events = st.get("raw_events")
        worker_kwargs = {
            "worker_id": worker_id,
            "job_queue": st["job_queue"],
            "config_path": config_path,
            "headless": st.get("headless", False),
            "runs_dir": str(st["runs_dir"]),
            "event_queue": raw_events,
            "stop_event": st["stop_event"],
            "step_delay_seconds": float(st.get("step_delay") or 0),
            "total_jobs": int(st.get("total_jobs") or 0),
            "allow_same_day_apply": bool(st.get("allow_same_day_apply", False)),
        }
        worker_kwargs.update(self._worker_kwargs_extras(st))
        p = Process(target=run_worker, args=(str(self._source), worker_kwargs), daemon=True)
        p.start()
        st.setdefault("processes", []).append(p)
        if stagger:
            time.sleep(self._stagger_seconds(st))

    def _signal_queue_workers_done(self, st: dict, emit) -> None:
        qs.signal_task_queue_workers_done(st, emit)

    def _before_finish_retry(self, st: dict, emit, *, spawn_fn: Callable[[int], int] | None = None) -> bool:
        if not self._retry_transient_errors:
            return False

        def _spawn(count: int) -> int:
            if spawn_fn is not None:
                return spawn_fn(count)
            spawned = 0
            for index in range(count):
                wid = len(st.get("processes") or []) + 1
                self._spawn_worker(st, wid, stagger=index < count - 1)
                spawned += 1
            return spawned

        return qs.start_transient_retry_pass(
            st,
            should_retry_message=self._retry_transient_errors,
            result_id_keys=self._result_id_keys,
            emit=emit,
            spawn_workers=_spawn,
        )

    def _supervise(self, job_id: str, raw_events, event_queue) -> None:
        st = self._jobs[job_id]

        def emit(evt: dict) -> None:
            evt["bot_id"] = self.bot_id
            evt["job_id"] = job_id
            event_queue.put(evt)

        emit(
            {
                "type": "started",
                "message": st["message"],
                "counters": self._counters(st),
            }
        )
        self._emit_csv_date_preview(st, emit)
        dupes = int(st.get("duplicate_rows_skipped") or 0)
        if dupes:
            if self._duplicate_row_log:
                msg = self._duplicate_row_log.replace("{n}", str(dupes))
            else:
                msg = (
                    f"Skipped {dupes} duplicate row(s) in CSV "
                    "(same identity as an earlier row)."
                )
            emit({"type": "log", "message": msg})

        def drain() -> bool:
            return self._drain_once(st, raw_events, emit)

        def finish() -> None:
            self._finish(st, emit)

        def before_finish() -> bool:
            return self._before_finish_retry(st, emit)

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
            progress_stall_after_sec=float(st.get("progress_stall_after_sec") or 90.0),
            before_finish=before_finish if self._retry_transient_errors else None,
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
        elif etype == "progress":
            if ev.get("activity"):
                st["last_worker_activity_at"] = time.monotonic()
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": "running",
                    "quote_id": None,
                    "message": ev.get("message", ""),
                }
            )
        elif etype == "task_claimed":
            iid = qs.item_id_from_event(
                ev,
                self._result_id_keys,
                composite_fields=self._dedupe_composite_fields,
            )
            display_id = str(ev.get("quote_id") or ev.get("loan_id") or iid or "").strip()
            st.setdefault("worker_in_flight", {})[wid] = iid
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": "running",
                    "quote_id": display_id or None,
                    "message": f"Working on {display_id or iid}" if (display_id or iid) else "Working…",
                }
            )
        elif etype == "task_release":
            iid = qs.item_id_from_event(
                ev,
                self._result_id_keys,
                composite_fields=self._dedupe_composite_fields,
            )
            st.setdefault("worker_in_flight", {})[wid] = ""
            if not st.get("finishing") and not qs.jobs_complete(st):
                if qs.requeue_item(st, iid, reason="released"):
                    emit({"type": "log", "worker_id": wid, "message": f"Re-queued {iid}"})
        elif etype == "result":
            result = ev.get("result", {})
            # 2026-11-10 (PrivateCompany2 Collection Cron): a "provisional" row is recorded now but is not a finished item yet
            # (its final result follows with "replaces"). Other bots never send these keys - unchanged for them.
            provisional = bool(ev.get("provisional"))
            replaces = bool(ev.get("replaces"))
            st.setdefault("worker_in_flight", {})[wid] = ""
            if not provisional:
                qs.mark_item_completed(st)
            iid = self._result_id(result)
            appended = True
            duplicate_success = False
            if iid:
                for idx, row in enumerate(st["results"]):
                    if self._result_id(row) != iid:
                        continue
                    if row.get("status") == "success":
                        duplicate_success = True
                        emit(
                            {
                                "type": "log",
                                "worker_id": wid,
                                "message": (
                                    f"Ignored duplicate result for {iid} "
                                    "(already succeeded this run)"
                                ),
                            }
                        )
                        break
                    if result.get("status") == "success" or replaces:
                        st["results"][idx] = result
                        appended = False
                    break
            if appended and not duplicate_success:
                st["results"].append(result)
            elif duplicate_success:
                result = next(
                    (row for row in st["results"] if self._result_id(row) == iid),
                    result,
                )
            try:
                out_path = Path(st["output_dir"]) / st["output_filename"]
                write_results_with_retry(
                    self._core,
                    st["results"],
                    out_path,
                    **self._write_results_export_options(st),
                )
            except Exception as exc:  # noqa: BLE001 - live rewrite must not kill supervision
                # A ModuleNotFoundError here used to kill this thread (2026-09-10).
                # Workers then sat in the queue holding Chrome and _finish never ran.
                emit({
                    "type": "log",
                    "message": (
                        f"Live results file not updated ({type(exc).__name__}: {exc}). "
                        "Run will still finish."
                    ),
                })
            counters = self._counters(st)
            emit({"type": "counters", "counters": counters})
            callback = getattr(self, "_result_callback", None)
            if callback is not None:
                try:
                    callback(st, result, emit)
                except Exception:  # noqa: BLE001 - a hook must not kill supervision
                    pass
            emit(
                {
                    "type": "worker_status",
                    "worker_id": wid,
                    "state": "running",
                    "quote_id": str(result.get("quote_id") or "").strip() or None,
                    "message": f"{result.get('status', '')}: {result.get('message', '')}",
                }
            )
            emit(
                {
                    "type": "result_row",
                    "row": self._format_result_for_ui(result),
                    "counters": counters,
                }
            )
        elif etype in ("worker_done", "worker_stopped", "worker_error"):
            if etype == "worker_error":
                qs.handle_worker_error(st, ev, self._result_id_keys)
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

    def _write_results_export_options(self, st: dict) -> dict:
        """Optional kwargs for write_results_with_retry (e.g. CSV instead of Excel)."""
        return {}

    def _default_finish_summary(self, st: dict, stats: dict) -> str:
        attempted = len(st["results"])
        return (
            f"Finished — {attempted}/{st['total_jobs']} attempted. "
            f"Applied {stats.get('success', 0)}, "
            f"Failures {stats.get('failure', 0)}, "
            f"Errors {stats.get('error', 0)}"
        )

    def _finish(self, st: dict, emit) -> None:
        stopped = qs.user_requested_stop(st)
        # Stay non-terminal until COMPLETE, Findings/results email, and SMS
        # finish. One-shot launchers poll st["state"] and return when it is
        # done; this supervise thread is a daemon, so process exit kills
        # deliver_analysis_findings_email (job 5634cb55 / 20261004_062124).
        out_path = Path(st["output_dir"]) / st["output_filename"]
        saved_path: Path | None = None
        write_err = ""
        try:
            write_results_with_retry(
                self._core,
                st["results"],
                out_path,
                bot_folder=self.name,
                runs_dir=st.get("runs_dir"),
                **self._write_results_export_options(st),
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

        stats = self._core.summarize_results(st["results"])
        attempted = len(st["results"])
        missing = max(0, st["total_jobs"] - attempted)
        msg = (
            self._finish_summary(st, stats)
            if self._finish_summary
            else self._default_finish_summary(st, stats)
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

        if st.get("send_email", True) and not stopped and st["results"] and saved_path is not None:
            try:
                elapsed = max(
                    0.0, time.monotonic() - float(st.get("started_at") or time.monotonic())
                )
                workers = int(st.get("notify_workers") or st.get("max_workers") or 1)
                if st.get("mode") == "ram_efficiency":
                    workers = max(workers, int(st.get("spawn_count") or 1))
                sent_to = self._email.send_results_email(
                    saved_path,
                    st["results"],
                    elapsed,
                    workers,
                    config_path=resolve_email_config(
                        self._core.resolve_config_path(self._core.DEFAULT_CONFIG)
                    ),
                    extra_recipients=st.get("email_to_extra"),
                    run_analysis=bool(st.get("run_analysis")),
                )
                msg += ". Email sent."
                if isinstance(sent_to, dict) and sent_to.get("kind") == "analysis_findings":
                    attach = sent_to.get("csv_name") or sent_to.get("attachment_name") or ""
                    n_policies = sent_to.get("scanned")
                    complete_name = sent_to.get("source_complete_csv") or saved_path.name
                    emit({
                        "type": "log",
                        "message": (
                            f"S.D.I.R email — {n_policies} policies from {complete_name} "
                            f"(this run only) — attachment: "
                            f"{attach or 'Sales Analysis - Findings.xlsx'}"
                        ),
                    })
                emit_email_send_logs(emit, sent_to)
                email_sms_footer = sms_footer_for_email(sent_to, status="sent")
                if isinstance(sent_to, dict):
                    kind = sent_to.get("kind") or sent_to.get("email_path") or "run"
                    attach_name = sent_to.get("csv_name") or ""
                    sidecar = f"sent ({kind}"
                    if attach_name:
                        sidecar += f" — {attach_name}"
                    if sent_to.get("attached") is False:
                        sidecar += ", no attachment"
                    sidecar += ")"
                else:
                    sidecar = "sent"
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
                    0.0, time.monotonic() - float(st.get("started_at") or time.monotonic())
                )
                workers = int(st.get("notify_workers") or st.get("max_workers") or 1)
                if st.get("mode") == "ram_efficiency":
                    workers = max(workers, int(st.get("spawn_count") or 1))
                cfg = self._core.resolve_config_path(self._core.DEFAULT_CONFIG)
                try:
                    sids = self._twilio.send_completion_sms(
                        st["results"],
                        elapsed,
                        workers,
                        config_path=cfg,
                        extra_footer=email_sms_footer,
                    )
                except TypeError:
                    sids = self._twilio.send_completion_sms(
                        st["results"],
                        elapsed,
                        workers,
                        config_path=cfg,
                    )
                msg += f". SMS sent ({len(sids)})."
                emit({"type": "log", "message": f"Twilio SMS sent to {len(sids)} recipient(s)."})
            except Exception as exc:  # noqa: BLE001
                emit({"type": "log", "message": f"Twilio SMS failed: {exc}"})
        elif not st.get("send_sms", True) and not stopped:
            emit({"type": "log", "message": "Twilio SMS skipped (toggle off)."})

        emit_chrome_cleanup(emit)
        st["state"] = "stopped" if stopped else "done"
        st["message"] = msg
        emit(
            {
                "type": "done",
                "stopped": stopped,
                "counters": self._counters(st),
                "message": msg,
                "output_path": str(saved_path) if saved_path is not None else str(out_path),
            }
        )
