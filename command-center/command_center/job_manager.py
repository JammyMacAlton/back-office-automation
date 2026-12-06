"""Job orchestration — one active job at a time (phase 1)."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from command_center.twilio_notify import maybe_send_start_sms

_COMMON_CONFIG_RELS = (
    "Config.txt",
    "config.txt",
    "config.ini",
    "source/Config.txt",
    "source/config.txt",
    "source/config.ini",
)


# If `done` never arrives after finishing (adapter crash / event-pump exit),
# flip the leftover job to idle so a remounted webview does not stay green.
FINISHING_WATCHDOG_SEC = 600.0
# Workers already exited but the event pump is still "running" (no `done`).
# That lock blocks every other bot. Clear it after this much silence with no live
# worker process (a bot's finish phase can be quiet for a minute or more).
GHOST_JOB_IDLE_SEC = 180.0
# After a run is cleared early, keep reading its queue this long so the bot's own late
# `done` (with its output paths -> auto-open, history) is still delivered.
LATE_DONE_GRACE_SEC = 900.0
# After the operator presses Stop, the bot has this long to confirm with `done`.
# Past it, the run is force-stopped again and released so the run bar cannot stay
# up for a run that is over (a bot stopped with no `done`).
STOP_CONFIRM_SEC = 60.0


def _log_event_error(event: dict) -> None:
    try:
        import traceback

        from paths import hub_root

        log = hub_root() / "command_center" / "event_errors.log"
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] type={event.get('type')} bot={event.get('bot_id')}\n")
            fh.write(traceback.format_exc() + "\n")
    except Exception:  # noqa: BLE001
        pass


@dataclass
class JobRecord:
    job_id: str
    bot_id: str
    state: str = "running"  # running | finishing | done | error | stopped
    counters: dict[str, Any] = field(default_factory=dict)
    workers: dict[int, dict[str, Any]] = field(default_factory=dict)
    message: str = ""
    started_at: float = field(default_factory=time.time)
    finishing_at: float | None = None
    last_event_at: float = field(default_factory=time.time)
    stop_requested_at: float | None = None


class JobManager:
    """
    Phase 1 policy: at most one active job across all bots.

    UI (and, later, AI) call this — never an adapter directly — so every
    caller shares the same event bus. See docs/FUTURE_AI_CONTROL.md.
    """

    def __init__(self) -> None:
        self._active: JobRecord | None = None
        self._on_event: Callable[[dict], None] | None = None
        self._pump_thread: threading.Thread | None = None
        self._current_adapter: Any = None

    def set_event_handler(self, handler: Callable[[dict], None]) -> None:
        """UI registers a callback for every normalized event (see adapter contract)."""
        self._on_event = handler

    @property
    def active(self) -> JobRecord | None:
        return self._active

    def is_running(self) -> bool:
        return self._active is not None and self._active.state in ("running", "finishing")

    def _release(self, record: JobRecord | None) -> None:
        if record is not None and self._active is record:
            self._active = None
            self._current_adapter = None

    def abandon_dead_job(self) -> bool:
        """Clear a leftover running/finishing record when the pump is already dead.

        A webview remount (or a fresh window on the same process) must not keep
        showing a bot as live after workers finished and the event pump exited.
        Returns True when a ghost job was dropped.
        """
        record = self._active
        if record is None:
            return False
        if record.state not in ("running", "finishing"):
            self._release(record)
            return True
        pump = self._pump_thread
        if pump is not None and pump.is_alive():
            return False
        record.state = "stopped"
        record.message = "Cleared leftover run — no job is active."
        self._release(record)
        return True

    def _adapter_job(self) -> dict | None:
        record = self._active
        adapter = self._current_adapter
        if record is None or adapter is None:
            return None
        jobs = getattr(adapter, "_jobs", None)
        if not isinstance(jobs, dict):
            return None
        st = jobs.get(record.job_id)
        return st if isinstance(st, dict) else None

    def _workers_alive(self) -> bool:
        st = self._adapter_job()
        if not st:
            return False
        # Thread-based adapters (NEW CONVERSION BOT, Store 3 PCA) keep their run in
        # st["thread"]; without this they always looked dead to the ghost check.
        runner = st.get("thread")
        if runner is not None:
            try:
                if runner.is_alive():
                    return True
            except Exception:
                pass
        for proc in st.get("processes") or []:
            try:
                if proc.is_alive():
                    return True
            except Exception:
                continue
        for slot in st.get("worker_slots") or []:
            proc = slot.get("process") if isinstance(slot, dict) else None
            if proc is None:
                continue
            try:
                if proc.is_alive():
                    return True
            except Exception:
                continue
        return False

    def _disk_job_finished(self) -> bool:
        st = self._adapter_job()
        if not st:
            return False
        runs_dir = st.get("runs_dir")
        if not runs_dir:
            return False
        try:
            return (Path(runs_dir) / "job_complete.flag").is_file()
        except OSError:
            return False

    def reconcile_ghost_job(self) -> bool:
        """Drop a running/finishing lock after workers are gone.

        ``abandon_dead_job`` only runs when the event pump thread is already
        dead. The recurring lock is the opposite: the pump stays alive forever
        because ``done`` never arrives, while worker processes have exited.
        """
        record = self._active
        if record is None or record.state not in ("running", "finishing"):
            return False
        if self._stop_unconfirmed(record):
            self._clear_unconfirmed_stop(record)
            return True
        if record.state == "finishing":
            # The bot is writing its output (merge, RESULTS.xlsx, emails) and its `done`
            # carries the file paths that auto-open needs. FINISHING_WATCHDOG_SEC covers
            # a finish that truly hangs.
            return False
        if self._workers_alive():
            return False
        # job_complete.flag is NOT proof the run ended: queue_supervision writes it when
        # finishing STARTS (and on Stop). Using it as a shortcut cleared nearly every
        # Bots stopped mid-finish on two days, so their results never opened.
        idle_for = time.time() - float(record.last_event_at or record.started_at)
        if idle_for < GHOST_JOB_IDLE_SEC:
            return False
        record.state = "stopped"
        record.message = "Cleared stale run — no workers left and no word from the bot."
        self._dispatch(
            {
                "type": "done",
                "bot_id": record.bot_id,
                "job_id": record.job_id,
                "counters": dict(record.counters),
                "message": record.message,
                "stopped": True,
            }
        )
        self._release(record)
        return True

    @staticmethod
    def _stop_unconfirmed(record: JobRecord) -> bool:
        if record.stop_requested_at is None:
            return False
        return time.time() - record.stop_requested_at >= STOP_CONFIRM_SEC

    def _clear_unconfirmed_stop(self, record: JobRecord) -> None:
        """Stop was pressed but `done` never came: stop again, then release the run."""
        adapter = self._current_adapter
        if self._workers_alive() and adapter is not None:
            try:
                if hasattr(adapter, "force_stop"):
                    adapter.force_stop(record.job_id)
                else:
                    adapter.stop(record.job_id)
            except Exception:  # noqa: BLE001 — releasing the run bar must still happen
                pass
        record.state = "stopped"
        record.message = (
            f"Stopped — the bot did not confirm within {int(STOP_CONFIRM_SEC)}s, "
            "so Command Center cleared the run."
        )
        self._dispatch(
            {
                "type": "done",
                "bot_id": record.bot_id,
                "job_id": record.job_id,
                "counters": dict(record.counters),
                "message": record.message,
                "stopped": True,
            }
        )
        self._release(record)

    def _find_bot_config(self, bot_entry: Any) -> Path | None:
        seen: set[Path] = set()
        candidates: list[Path] = []
        for rel in bot_entry.manifest.get("config_files") or []:
            candidates.append(bot_entry.root / rel)
        for rel in _COMMON_CONFIG_RELS:
            candidates.append(bot_entry.root / rel)
        for path in candidates:
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            if path.is_file():
                return path
        return None

    def _estimate_start_rows(self, bot_entry: Any, job: dict) -> int | None:
        csv_path = str(job.get("csv_path") or "").strip()
        if not csv_path:
            return None
        adapter = bot_entry.adapter
        try:
            if hasattr(adapter, "preview_input"):
                preview = adapter.preview_input(csv_path) or {}
                raw = preview.get("row_count")
                if raw is not None:
                    return int(raw)
                raw = preview.get("raw_count")
                if raw is not None:
                    return int(raw)
                count = preview.get("unique_count")
                if count is not None:
                    return int(count)
                count = preview.get("count")
                if count is not None:
                    return int(count)
        except Exception:
            pass
        try:
            if hasattr(adapter, "scan_input"):
                scan = adapter.scan_input(csv_path, manifest=bot_entry.manifest) or {}
                count = scan.get("row_count")
                if count is not None:
                    return int(count)
        except Exception:
            pass
        return None

    def _send_start_sms_if_enabled(self, bot_entry: Any, job: dict) -> None:
        if job.get("_start_sms_sent"):
            return
        if not bool(job.get("send_sms", True)):
            return
        config_path = self._find_bot_config(bot_entry)
        if config_path is None:
            if self._on_event:
                self._on_event(
                    {
                        "type": "log",
                        "message": "Twilio start SMS skipped: no bot Config.txt found.",
                        "bot_id": bot_entry.id,
                    }
                )
            return
        title = str(bot_entry.manifest.get("name") or bot_entry.folder or "Bot")
        rows_total = self._estimate_start_rows(bot_entry, job)
        maybe_send_start_sms(
            job,
            title=title,
            rows_total=rows_total,
            caller_file=__file__,
            config_path=config_path,
        )

    def start(self, bot_entry: Any, job: dict) -> dict:
        """
        Returns {"ok": True, "job_id": str} or {"ok": False, "errors": [str, ...]}.
        Never raises for expected validation failures.
        """
        if self.is_running():
            return {"ok": False, "errors": ["A job is already running. Stop it first."]}
        if bot_entry.adapter is None:
            return {
                "ok": False,
                "errors": [bot_entry.manifest.get("_load_error", "This bot failed to load.")],
            }

        errors = bot_entry.adapter.validate(job)
        if errors:
            return {"ok": False, "errors": errors}

        event_q: "queue.Queue[dict]" = queue.Queue()
        try:
            job_id = bot_entry.adapter.start(job, event_q)
        except Exception as exc:  # noqa: BLE001 — surface to UI, don't crash the hub
            return {"ok": False, "errors": [str(exc)]}
        try:
            self._send_start_sms_if_enabled(bot_entry, job)
        except Exception as exc:  # noqa: BLE001
            if self._on_event:
                self._on_event(
                    {
                        "type": "log",
                        "message": f"Twilio start SMS failed: {exc}",
                        "bot_id": bot_entry.id,
                        "job_id": job_id,
                    }
                )

        record = JobRecord(job_id=job_id, bot_id=bot_entry.id, message="Starting…")
        self._active = record
        self._current_adapter = bot_entry.adapter

        self._pump_thread = threading.Thread(
            target=self._pump, args=(event_q, record), daemon=True
        )
        self._pump_thread.start()
        return {"ok": True, "job_id": job_id}

    def stop(self, force: bool = False) -> dict:
        if not self._active or self._current_adapter is None:
            return {"ok": False, "errors": ["No active job."]}
        if self._active.stop_requested_at is None:
            self._active.stop_requested_at = time.time()
        try:
            if force and hasattr(self._current_adapter, "force_stop"):
                self._current_adapter.force_stop(self._active.job_id)
            else:
                self._current_adapter.stop(self._active.job_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "errors": [str(exc)]}
        return {"ok": True}

    def status(self) -> dict:
        if not self._active or self._active.state not in ("running", "finishing"):
            return {"state": "idle", "counters": {}, "workers": {}, "message": ""}
        r = self._active
        return {
            "job_id": r.job_id,
            "bot_id": r.bot_id,
            "state": r.state,
            "counters": r.counters,
            "workers": r.workers,
            "message": r.message,
            "started_at": r.started_at,
        }

    def _dispatch(self, event: dict) -> None:
        """Hand one event to the UI handler; a handler failure must never kill the pump."""
        if not self._on_event:
            return
        try:
            self._on_event(event)
        except Exception:  # noqa: BLE001
            _log_event_error(event)

    def _finishing_expired(self, record: JobRecord) -> bool:
        if record.state != "finishing":
            return False
        started = record.finishing_at or record.started_at
        return time.time() - started >= FINISHING_WATCHDOG_SEC

    def _force_done(self, record: JobRecord) -> None:
        record.state = "done"
        record.message = record.message or "Finished."
        self._dispatch(
            {
                "type": "done",
                "bot_id": record.bot_id,
                "job_id": record.job_id,
                "counters": dict(record.counters),
                "message": record.message,
            }
        )
        self._release(record)

    def _pump(self, event_q: "queue.Queue[dict]", record: JobRecord) -> None:
        """Drain the adapter's normalized event stream and fan it out to the UI."""
        released_at: float | None = None
        while True:
            if released_at is None and self._active is record and self._finishing_expired(record):
                self._force_done(record)
            try:
                event = event_q.get(timeout=1.0)
            except queue.Empty:
                if self._active is not record:
                    # Cleared early (ghost / unconfirmed stop / finishing watchdog) - by
                    # this thread or the heartbeat's. Keep listening for the bot's own
                    # late `done` for a while, then give up.
                    released_at = released_at or time.time()
                    if time.time() - released_at >= LATE_DONE_GRACE_SEC:
                        return
                    continue
                if record.state not in ("running", "finishing"):
                    self._release(record)
                    return
                self.reconcile_ghost_job()
                continue

            if self._active is not record:
                # The run was cleared early, but this is the bot's own `done`: it carries
                # the output paths (auto-open, history). Deliver it unless a newer run has
                # started - that one must not be touched by an old run's events.
                released_at = released_at or time.time()
                etype = event.get("type")
                if self._active is None and etype in ("done", "error"):
                    self._dispatch(event)
                if etype in ("done", "error") or self._active is not None:
                    return
                continue
            record.last_event_at = time.time()
            etype = event.get("type")
            # Loan Mod / older adapters emit "result"; UI expects "result_row".
            if etype == "result":
                row = event.get("row") or event.get("result") or {}
                event = {
                    **event,
                    "type": "result_row",
                    "row": row,
                }
                etype = "result_row"

            if etype == "worker_status":
                wid = event.get("worker_id")
                if wid is not None:
                    record.workers[wid] = {
                        "state": event.get("state", "running"),
                        "quote_id": event.get("quote_id"),
                        "message": event.get("message", ""),
                    }
            elif etype == "counters":
                record.counters.update(event.get("counters", {}))
            elif etype == "result_row":
                if event.get("counters"):
                    record.counters.update(event.get("counters") or {})
            elif etype == "started":
                record.message = event.get("message", record.message)
                if event.get("counters"):
                    record.counters.update(event.get("counters") or {})
            elif etype == "finishing":
                record.state = "finishing"
                if record.finishing_at is None:
                    record.finishing_at = time.time()
                record.message = event.get("message", "Finishing…")
                if event.get("counters"):
                    record.counters.update(event.get("counters") or {})
            elif etype == "done":
                record.counters.update(event.get("counters", {}))
                record.message = event.get("message", record.message)
                record.state = "stopped" if event.get("stopped") else "done"
                if event.get("output_path"):
                    record.counters.setdefault("_output_path", event["output_path"])
            elif etype == "error":
                record.state = "error"
                record.message = event.get("message", record.message)

            self._dispatch(event)

            if etype in ("done", "error"):
                self._release(record)
                return
