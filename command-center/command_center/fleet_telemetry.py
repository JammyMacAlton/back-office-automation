"""Fleet telemetry bus — rich run data synced through shared Fleet/Telemetry/.

Every Command Center writes:
  Fleet/Telemetry/<hostname>/state.json       — rolling snapshot (counters, workers, last row)
  Fleet/Telemetry/<hostname>/events.jsonl     — append-only event stream (rotated)
  Fleet/Telemetry/<hostname>/runs/<run_id>/   — per-run rows, logs, workers

Hub admin reads merged snapshots from local dist, shared drive, and admin project copy.
Never raises from hot paths.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

try:
    from fleet_disk_io import (
        DEST_WRITE_TIMEOUT_SEC,
        TELEMETRY_FRESH_SEC,
        append_path,
        atomic_write_path,
        get_fleet_disk_io,
        partition_local_first,
        probe_fleet_paths,
        run_with_timeout,
    )
except ImportError:
    from command_center.fleet_disk_io import (  # type: ignore[no-redef]
        DEST_WRITE_TIMEOUT_SEC,
        TELEMETRY_FRESH_SEC,
        append_path,
        atomic_write_path,
        get_fleet_disk_io,
        partition_local_first,
        probe_fleet_paths,
        run_with_timeout,
    )

try:
    from publish_sync import (
        SHARED_DEST,
        dest_exe_dir,
        fleet_write_dirs,
        is_fleet_conflict_hostname,
        this_copy_fleet_dir,
    )
except ImportError:
    from command_center.publish_sync import (  # type: ignore[no-redef]
        SHARED_DEST,
        dest_exe_dir,
        fleet_write_dirs,
        is_fleet_conflict_hostname,
        this_copy_fleet_dir,
    )

_LOG = logging.getLogger(__name__)

TELEMETRY_SEGMENT = Path("Fleet") / "Telemetry"
EVENTS_MAX_LINES = 2000
EVENTS_TRIM_TO = 1500
LOG_THROTTLE_SEC = 1.5
RECENT_LOG_CAP = 40
RECENT_ROW_CAP = 500
# Per-row/per-log writes are collected and written together this often. Every
# file here is OneDrive-synced: one finished row used to rewrite 12 files (rows,
# events, state x 4 Fleet folders), dozens per second during a run, and the
# hub's OneDrive froze the second a run started (2026-10-05). The hub calls
# telemetry fresh for 90s, so 10s batches change nothing it shows. Run start,
# run finish and app close still write immediately.
FLUSH_INTERVAL_SEC = 10.0

_ADMIN_HUB = Path(
    r"C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test"
)

_writer: "FleetTelemetryWriter | None" = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _safe_segment(text: str) -> str:
    cleaned = "".join(c if c not in '<>:"/\\|?*' else "_" for c in (text or "").strip())
    return cleaned.strip(" .") or "Unknown"


def _hostname() -> str:
    return socket.gethostname()


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, TypeError):
        return None


def telemetry_write_dirs(root: Path | None = None) -> list[Path]:
    """All host telemetry folders this machine should write to."""
    base = root or hub_root()
    host = _safe_segment(_hostname())
    dirs: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        folder = path / host
        key = str(folder).casefold()
        if key in seen:
            return
        seen.add(key)
        dirs.append(folder)

    add(this_copy_fleet_dir(base) / "Telemetry")
    admin_dist = _ADMIN_HUB / "dist" / "Command Center" / "Fleet" / "Telemetry"
    if admin_dist.parent.parent.is_dir():
        add(admin_dist)
    if SHARED_DEST.exists():
        # must match telemetry_read_roots(): the "Fleet" segment was missing, so
        # these copies landed in dist\Command Center\Telemetry, which nothing reads
        add(dest_exe_dir(SHARED_DEST) / "Fleet" / "Telemetry")
        add(SHARED_DEST / "Fleet" / "Telemetry")
    return dirs


def telemetry_read_roots(extra: list[Path] | None = None) -> list[Path]:
    """Search roots for remote/host telemetry (newest state.json wins per hostname)."""
    candidates: list[Path] = [
        this_copy_fleet_dir(hub_root()) / "Telemetry",
    ]
    admin_tel = _ADMIN_HUB / "dist" / "Command Center" / "Fleet" / "Telemetry"
    if _ADMIN_HUB.is_dir():
        candidates.append(admin_tel)
    if SHARED_DEST.exists():
        candidates.append(dest_exe_dir(SHARED_DEST) / "Fleet" / "Telemetry")
    if extra:
        candidates.extend(extra)
    roots: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path).casefold()
        if key in seen:
            continue
        if path.parent.is_dir() or path.is_dir():
            seen.add(key)
            roots.append(path)
    return roots


class FleetTelemetryWriter:
    """Process-local telemetry writer for the active CC instance."""

    def __init__(self) -> None:
        self.hostname = _hostname()
        self.user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        self._run_id: str | None = None
        self._run_bot_id: str | None = None
        self._run_bot_name: str | None = None
        self._run_bot_version: str | None = None
        self._run_csv: str | None = None
        self._run_started_at: str | None = None
        self._last_log_at = 0.0
        self._io = get_fleet_disk_io()
        # write-behind buffers, keyed by (file name, destination folders)
        self._buf_lock = threading.Lock()
        self._pending_appends: dict[tuple[str, tuple[str, ...]], list[str]] = {}
        self._pending_files: dict[tuple[str, tuple[str, ...]], str] = {}
        self._state_dirs: tuple[str, ...] | None = None
        self._last_flush_at = 0.0
        self._flush_count = 0
        self._flusher: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "hostname": self.hostname,
            "user": self.user,
            "updated_at": _now_iso(),
            "cc_open": True,
            "run_active": False,
            "run_id": None,
            "bot_id": None,
            "bot_name": None,
            "bot_version": None,
            "csv_path": None,
            "run_started_at": None,
            "run_message": "",
            "counters": {},
            "workers": {},
            "last_row": None,
            "recent_logs": [],
            "recent_rows": [],
        }

    def _host_dirs(self) -> list[Path]:
        return telemetry_write_dirs()

    def _run_dirs(self, run_id: str) -> list[Path]:
        rel = Path("runs") / run_id
        return [folder / rel for folder in self._host_dirs()]

    def _control_log_path(self) -> Path | None:
        dirs = self._host_dirs()
        return (dirs[0] / "control_log.jsonl") if dirs else None

    def _append_control_log(self, record: dict[str, Any]) -> None:
        path = self._control_log_path()
        if not path:
            return
        line = json.dumps(record, ensure_ascii=False) + "\n"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    # ---- write-behind batching (see FLUSH_INTERVAL_SEC) ---------------------
    # Destinations are captured when the data is produced, not when it is
    # flushed, so a flush can never land somewhere the caller did not intend.

    def _write_run_file(self, run_id: str, name: str, text: str) -> None:
        dirs = tuple(str(d) for d in self._run_dirs(run_id))
        with self._buf_lock:
            self._pending_files[(name, dirs)] = text  # latest content wins
        self._ensure_flusher()

    def _append_run_file(self, run_id: str, name: str, line: str) -> None:
        dirs = tuple(str(d) for d in self._run_dirs(run_id))
        with self._buf_lock:
            self._pending_appends.setdefault((name, dirs), []).append(line)
        self._ensure_flusher()

    def _emit_event(self, etype: str, payload: dict[str, Any]) -> None:
        record = {"ts": _now_iso(), "type": etype, **payload}
        line = json.dumps(record, ensure_ascii=False) + "\n"
        dirs = tuple(str(d) for d in self._host_dirs())
        with self._buf_lock:
            self._pending_appends.setdefault(("events.jsonl", dirs), []).append(line)
        self._ensure_flusher()

    def _flush_state(self) -> None:
        dirs = tuple(str(d) for d in self._host_dirs())
        with self._buf_lock:
            self._state_dirs = dirs  # marks state dirty
        self._ensure_flusher()

    def _flush_state_now(self) -> None:
        if self._state_dirs is None:
            self._flush_state()
        self._do_flush()
        self._io.drain_sync(timeout=15.0)

    def _ensure_flusher(self) -> None:
        if self._flusher is not None and self._flusher.is_alive():
            return
        self._flusher = threading.Thread(
            target=self._flush_loop, name="fleet-telemetry-flush", daemon=True
        )
        self._flusher.start()

    def _flush_loop(self) -> None:
        while True:
            time.sleep(1.0)
            try:
                with self._buf_lock:
                    pending = bool(
                        self._pending_appends or self._pending_files or self._state_dirs
                    )
                if pending and time.monotonic() - self._last_flush_at >= FLUSH_INTERVAL_SEC:
                    self._do_flush()
            except Exception:  # noqa: BLE001 - telemetry must never crash anything
                _LOG.debug("telemetry flush loop error", exc_info=True)

    def _do_flush(self) -> None:
        with self._buf_lock:
            appends, self._pending_appends = self._pending_appends, {}
            files, self._pending_files = self._pending_files, {}
            state_dirs, self._state_dirs = self._state_dirs, None
            self._last_flush_at = time.monotonic()
            self._flush_count += 1
            rotate_due = self._flush_count % 30 == 0
        for (name, dirs), lines in appends.items():
            self._enqueue_append([Path(d) for d in dirs], name, "".join(lines),
                                 rotate=rotate_due and name == "events.jsonl")
        for (name, dirs), text in files.items():
            self._io.enqueue_atomic_multidest([Path(d) for d in dirs], name, text)
        if state_dirs is not None:
            try:
                self._state["updated_at"] = _now_iso()
                text = json.dumps(dict(self._state), indent=2) + "\n"
            except (RuntimeError, TypeError, ValueError):
                # state changed mid-serialise on another thread: retry next tick
                with self._buf_lock:
                    self._state_dirs = self._state_dirs or state_dirs
                return
            self._io.enqueue_atomic_multidest([Path(d) for d in state_dirs], "state.json", text)

    def _enqueue_append(self, dirs: list[Path], name: str, blob: str, *, rotate: bool) -> None:
        def job() -> None:
            ordered = partition_local_first(dirs)
            for i, folder in enumerate(ordered):
                path = folder / name
                timeout = 0.0 if i == 0 else DEST_WRITE_TIMEOUT_SEC
                if run_with_timeout(lambda p=path: append_path(p, blob), timeout, str(path)):
                    self._io.mark_io_ok()
                if rotate and path.is_file():
                    try:
                        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                    except OSError:
                        lines = []
                    if len(lines) > EVENTS_MAX_LINES:
                        trimmed = "\n".join(lines[-EVENTS_TRIM_TO:]) + "\n"
                        run_with_timeout(
                            lambda p=path, t=trimmed: atomic_write_path(p, t),
                            timeout,
                            str(path),
                        )

        self._io.enqueue(job)

    def _enqueue_run_started(
        self,
        run_id: str,
        manifest_text: str,
        event_line: str,
        state_text: str,
    ) -> None:
        host_dirs = self._host_dirs()
        run_dirs = self._run_dirs(run_id)
        workers_text = json.dumps({}, indent=2) + "\n"

        def job() -> None:
            ordered_hosts = partition_local_first(host_dirs)
            for i, folder in enumerate(ordered_hosts):
                timeout = 0.0 if i == 0 else DEST_WRITE_TIMEOUT_SEC
                run_folder = folder / "runs" / run_id
                for fname, body in (
                    ("manifest.json", manifest_text),
                    ("workers.json", workers_text),
                ):
                    path = run_folder / fname
                    run_with_timeout(
                        lambda p=path, t=body: atomic_write_path(p, t), timeout, str(path)
                    )
                ev_path = folder / "events.jsonl"
                run_with_timeout(
                    lambda p=ev_path: append_path(p, event_line), timeout, str(ev_path)
                )
                st_path = folder / "state.json"
                if run_with_timeout(
                    lambda p=st_path, t=state_text: atomic_write_path(p, t), timeout, str(st_path)
                ):
                    self._io.mark_io_ok()

        self._io.enqueue(job)

    def _clear_idle_snapshot(self) -> None:
        """Drop finished-run fields so idle telemetry does not look like an active run."""
        self._state["run_id"] = None
        self._state["bot_id"] = None
        self._state["bot_name"] = None
        self._state["bot_version"] = None
        self._state["csv_path"] = None
        self._state["run_started_at"] = None
        self._state["run_message"] = ""
        self._state["counters"] = {}
        self._state["workers"] = {}
        self._state["last_row"] = None
        self._state["recent_rows"] = []

    def sync_presence(
        self,
        job_status: dict | None,
        bot_catalog: dict[str, dict[str, str]] | None = None,
    ) -> None:
        status = job_status or {}
        catalog = bot_catalog or {}
        run_state = str(status.get("state") or "idle")
        bot_id = str(status.get("bot_id") or "") or None
        bot_meta = catalog.get(bot_id or "", {}) if bot_id else {}
        self._state["cc_open"] = True
        self._state["presence_run_state"] = run_state
        if run_state in {"running", "stopping", "finishing"} and bot_id:
            self._state["run_active"] = True
            self._state["bot_id"] = bot_id
            self._state["bot_name"] = bot_meta.get("name") or bot_id
            self._state["bot_version"] = bot_meta.get("version") or ""
            counters = status.get("counters")
            if isinstance(counters, dict):
                self._state["counters"] = dict(counters)
            workers = status.get("workers")
            if isinstance(workers, dict):
                self._state["workers"] = dict(workers)
            message = status.get("message")
            if message:
                self._state["run_message"] = str(message)
        elif run_state in {"done", "error", "stopped", "idle", "closed"}:
            self._state["run_active"] = False
            self._clear_idle_snapshot()
        if run_state == "closed":
            self._state["cc_open"] = False
            self._state["presence_run_state"] = "idle"
        self._flush_state()

    def record_event(
        self,
        event: dict[str, Any],
        job_status: dict | None = None,
        run_meta: dict | None = None,
        bot_catalog: dict[str, dict[str, str]] | None = None,
    ) -> None:
        etype = str(event.get("type") or "")
        status = job_status or {}
        meta = run_meta or {}
        catalog = bot_catalog or {}

        if etype == "started":
            self._run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
            bot_id = str(meta.get("bot_id") or status.get("bot_id") or "")
            bot_meta = catalog.get(bot_id, {})
            self._run_bot_id = bot_id or None
            self._run_bot_name = str(meta.get("bot_name") or bot_meta.get("name") or bot_id)
            self._run_bot_version = str(bot_meta.get("version") or "")
            self._run_csv = str(meta.get("csv_path") or "")
            self._run_started_at = _now_iso()
            self._state.update(
                {
                    "run_active": True,
                    "run_id": self._run_id,
                    "bot_id": self._run_bot_id,
                    "bot_name": self._run_bot_name,
                    "bot_version": self._run_bot_version,
                    "csv_path": self._run_csv,
                    "run_started_at": self._run_started_at,
                    "run_message": str(event.get("message") or ""),
                    "counters": dict(event.get("counters") or {}),
                    "workers": {},
                    "last_row": None,
                    "recent_rows": [],
                    "recent_logs": [],
                }
            )
            manifest = {
                "run_id": self._run_id,
                "hostname": self.hostname,
                "user": self.user,
                "bot_id": self._run_bot_id,
                "bot_name": self._run_bot_name,
                "bot_version": self._run_bot_version,
                "csv_path": self._run_csv,
                "started_at": self._run_started_at,
                "state": "running",
            }
            manifest_text = json.dumps(manifest, indent=2) + "\n"
            self._state["updated_at"] = _now_iso()
            state_text = json.dumps(self._state, indent=2) + "\n"
            event_line = (
                json.dumps(
                    {
                        "ts": _now_iso(),
                        "type": "run_start",
                        "run_id": self._run_id,
                        "bot_id": self._run_bot_id,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            self._do_flush()  # earlier buffered events first, so events.jsonl stays ordered
            self._enqueue_run_started(self._run_id, manifest_text, event_line, state_text)
            probe = probe_fleet_paths(
                self._host_dirs(), fleet_write_dirs(), self.hostname
            )
            self._append_control_log(
                {"ts": _now_iso(), "type": "fleet_path_probe", **probe}
            )
            self._flush_state()
            return

        if etype == "counters":
            counters = event.get("counters")
            if isinstance(counters, dict):
                self._state["counters"] = dict(counters)
            self._emit_event("counters", {"counters": self._state.get("counters") or {}})
            self._flush_state()
            return

        if etype == "finishing":
            counters = event.get("counters")
            if isinstance(counters, dict):
                self._state["counters"] = dict(counters)
            message = event.get("message")
            if message:
                self._state["run_message"] = str(message)
            self._state["run_active"] = True
            self._emit_event(
                "finishing",
                {
                    "counters": self._state.get("counters") or {},
                    "message": self._state.get("run_message") or "",
                },
            )
            self._flush_state()
            return

        if etype == "worker_status":
            wid = event.get("worker_id")
            if wid is not None:
                workers = dict(self._state.get("workers") or {})
                workers[str(wid)] = {
                    "state": event.get("state", "running"),
                    "quote_id": event.get("quote_id"),
                    "message": event.get("message", ""),
                    "updated_at": _now_iso(),
                }
                self._state["workers"] = workers
                if self._run_id:
                    wtext = json.dumps(workers, indent=2) + "\n"
                    run_id_snap = self._run_id
                    self._write_run_file(run_id_snap, "workers.json", wtext)
            self._emit_event("worker_status", {"worker_id": wid, "state": event.get("state")})
            self._flush_state()
            return

        if etype == "result_row":
            row = event.get("row") or {}
            counters = event.get("counters")
            if isinstance(counters, dict):
                self._state["counters"] = dict(counters)
            compact = {
                "ts": _now_iso(),
                "quote_id": row.get("quote_id") or row.get("Quote ID") or "",
                "name": row.get("name") or row.get("Name") or "",
                "status": row.get("status") or row.get("Status") or "",
                "error_type": row.get("error_type") or "",
                "loan_id": row.get("loan_id") or row.get("Loan Id") or "",
                "error_message": (row.get("error_message") or row.get("Message") or "")[:240],
            }
            self._state["last_row"] = compact
            recent = list(self._state.get("recent_rows") or [])
            recent.append(compact)
            self._state["recent_rows"] = recent[-RECENT_ROW_CAP:]
            if self._run_id:
                line = json.dumps(compact, ensure_ascii=False) + "\n"
                run_id_snap = self._run_id
                self._append_run_file(run_id_snap, "rows.jsonl", line)
            self._emit_event("result_row", compact)
            self._flush_state()
            return

        if etype == "log":
            msg = str(event.get("message") or "").strip()
            if not msg:
                return
            now = time.monotonic()
            if now - self._last_log_at < LOG_THROTTLE_SEC:
                return
            self._last_log_at = now
            entry = {"ts": _now_iso(), "message": msg[:500]}
            logs = list(self._state.get("recent_logs") or [])
            logs.append(entry)
            self._state["recent_logs"] = logs[-RECENT_LOG_CAP:]
            if self._run_id:
                line = json.dumps(entry, ensure_ascii=False) + "\n"
                run_id_snap = self._run_id
                self._append_run_file(run_id_snap, "logs.jsonl", line)
            self._emit_event("log", {"message": entry["message"]})
            self._flush_state()
            return

        if etype in {"done", "error"}:
            counters = event.get("counters")
            if isinstance(counters, dict):
                self._state["counters"] = dict(counters)
            self._state["run_active"] = False
            self._state["run_message"] = str(event.get("message") or self._state.get("run_message") or "")
            finish_state = "stopped" if event.get("stopped") else ("error" if etype == "error" else "finished")
            if self._run_id:
                manifest = {
                    "run_id": self._run_id,
                    "hostname": self.hostname,
                    "user": self.user,
                    "bot_id": self._run_bot_id,
                    "bot_name": self._run_bot_name,
                    "bot_version": self._run_bot_version,
                    "csv_path": self._run_csv,
                    "started_at": self._run_started_at,
                    "finished_at": _now_iso(),
                    "state": finish_state,
                    "output_path": event.get("output_path") or "",
                    "counters": self._state.get("counters") or {},
                }
                text = json.dumps(manifest, indent=2) + "\n"
                run_id_snap = self._run_id
                self._write_run_file(run_id_snap, "manifest.json", text)
            self._emit_event(
                "run_finish",
                {
                    "run_id": self._run_id,
                    "state": finish_state,
                    "counters": self._state.get("counters") or {},
                },
            )
            self._clear_idle_snapshot()
            self._flush_state_now()
            self._run_id = None
            return

        if job_status:
            self.sync_presence(job_status, bot_catalog)


def _writer_instance() -> FleetTelemetryWriter:
    global _writer
    if _writer is None:
        _writer = FleetTelemetryWriter()
        w = _writer
        get_fleet_disk_io().set_stall_context(
            run_active=lambda: bool(w._state.get("run_active")),
            counters=lambda: dict(w._state.get("counters") or {}),
            run_id=lambda: w._run_id,
            control_log_path=w._control_log_path,
        )
    return _writer


def record_bot_event(
    event: dict[str, Any],
    job_status: dict | None = None,
    run_meta: dict | None = None,
    bot_catalog: dict[str, dict[str, str]] | None = None,
) -> None:
    try:
        _writer_instance().record_event(event, job_status, run_meta, bot_catalog)
    except Exception:
        _LOG.debug("record_bot_event failed", exc_info=True)


def sync_fleet_presence(
    job_status: dict | None = None,
    bot_catalog: dict[str, dict[str, str]] | None = None,
) -> None:
    try:
        _writer_instance().sync_presence(job_status, bot_catalog)
    except Exception:
        _LOG.debug("sync_fleet_presence failed", exc_info=True)


def mark_closed() -> None:
    """Window is going away — do not leave run_active true on disk."""
    try:
        writer = _writer_instance()
        writer.sync_presence({"state": "closed"}, {})
        writer._flush_state_now()
        get_fleet_disk_io().drain_sync(timeout=15.0)
    except Exception:
        _LOG.debug("mark_closed failed", exc_info=True)


def flush_pending() -> None:
    """Synchronously write out anything the background writer thread hasn't
    gotten to yet. Call this on app shutdown."""
    try:
        writer = _writer_instance()
        writer._flush_state_now()
        get_fleet_disk_io().drain_sync(timeout=15.0)
    except Exception:
        _LOG.debug("flush_pending failed", exc_info=True)


def _merge_state(host: str, states: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any] | None:
    if not states:
        return None
    best: dict[str, Any] | None = None
    best_ts = -1.0
    for path, data in states:
        updated = str(data.get("updated_at") or "")
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        score = mtime
        if updated:
            try:
                dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
                score = max(score, dt.timestamp())
            except (TypeError, ValueError):
                pass
        if score >= best_ts:
            best_ts = score
            best = data
    if best is not None:
        best = dict(best)
        best["hostname"] = host
    return best


def _load_rows_from_run(host: str, run_id: str | None, limit: int = 50) -> list[dict[str, Any]]:
    if not run_id:
        return []
    host_seg = _safe_segment(host)
    rows: list[dict[str, Any]] = []
    for root in telemetry_read_roots():
        path = root / host_seg / "runs" / run_id / "rows.jsonl"
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines[-limit:]:
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except json.JSONDecodeError:
                continue
        if rows:
            break
    return rows[-limit:]


def read_telemetry(hostname: str, *, row_limit: int = 50) -> dict[str, Any]:
    host = _safe_segment(hostname)
    states: list[tuple[Path, dict[str, Any]]] = []
    for root in telemetry_read_roots():
        path = root / host / "state.json"
        data = _read_json(path)
        if data:
            states.append((path, data))
    state = _merge_state(host, states)
    if not state:
        return {"ok": False, "hostname": host, "error": "no telemetry"}
    run_id = str(state.get("run_id") or "")
    disk_rows = _load_rows_from_run(host, run_id, limit=row_limit) if run_id else []
    recent = list(state.get("recent_rows") or [])
    if len(disk_rows) > len(recent):
        recent = disk_rows
    return {
        "ok": True,
        "hostname": host,
        "state": state,
        "rows": recent[-row_limit:],
        "counters": state.get("counters") or {},
        "workers": state.get("workers") or {},
        "run_active": bool(state.get("run_active")),
    }


def read_all_telemetry() -> list[dict[str, Any]]:
    hosts: set[str] = set()
    for root in telemetry_read_roots():
        if not root.is_dir():
            continue
        for path in root.iterdir():
            if not path.is_dir() or is_fleet_conflict_hostname(path.name):
                continue
            if (path / "state.json").is_file():
                hosts.add(path.name)
    out: list[dict[str, Any]] = []
    for host in sorted(hosts, key=str.casefold):
        snap = read_telemetry(host, row_limit=10)
        if snap.get("ok"):
            out.append(snap)
    return out


def _telemetry_age_sec(updated_at: str | None) -> float | None:
    if not updated_at:
        return None
    try:
        dt = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
        return max(0.0, time.time() - dt.timestamp())
    except (TypeError, ValueError):
        return None


def _classify_presence(row: dict, tel_updated_at: str | None) -> tuple[str, bool]:
    run_state = str(row.get("run_state") or "idle")
    online = bool(row.get("online"))
    tel_age = _telemetry_age_sec(tel_updated_at)
    if run_state in {"running", "finishing", "stopping"}:
        if tel_age is not None and tel_age <= TELEMETRY_FRESH_SEC:
            return "running_fresh", False
        return "remote_stale", True
    if online and run_state == "idle":
        return "idle", False
    if not online:
        # Command Center never said it closed, so it may well still be running a
        # bot -- its updates just are not arriving (usually a stalled OneDrive).
        if row.get("not_reporting"):
            return "not_reporting", True
        return "offline", False
    return "idle", False


def enrich_computers(computers: list[dict]) -> list[dict]:
    """Merge telemetry snapshots into fleet computer rows for the hub UI."""
    tel_by_host = {str(t.get("hostname") or "").casefold(): t for t in read_all_telemetry()}
    enriched: list[dict] = []
    for pc in computers:
        row = dict(pc)
        host = str(row.get("hostname") or "")
        tel = tel_by_host.get(host.casefold())
        if not tel:
            presence, tel_stale = _classify_presence(row, None)
            row.setdefault("presence", presence)
            row.setdefault("telemetry_stale", tel_stale)
            enriched.append(row)
            continue
        state = tel.get("state") or {}
        run_active = bool(state.get("run_active"))
        if run_active:
            counters = tel.get("counters") or state.get("counters") or row.get("counters") or {}
        else:
            counters = row.get("counters") or {}
            if row.get("run_state") != "running":
                counters = {}
        row["counters"] = counters
        updated_at = state.get("updated_at")
        row["telemetry"] = {
            "run_active": bool(state.get("run_active")),
            "run_id": state.get("run_id"),
            "bot_name": state.get("bot_name"),
            "bot_version": state.get("bot_version"),
            "last_row": state.get("last_row"),
            "recent_logs": (state.get("recent_logs") or [])[-5:],
            "workers": tel.get("workers") or {},
            "updated_at": updated_at,
        }
        presence, tel_stale = _classify_presence(row, str(updated_at or "") or None)
        row["presence"] = presence
        row["telemetry_stale"] = tel_stale
        if row.get("run_state") == "running" and counters:
            ok = counters.get("Success")
            fail = counters.get("Failed")
            rem = counters.get("Remaining")
            parts = []
            if isinstance(ok, (int, float)) and isinstance(fail, (int, float)):
                parts.append(f"{int(ok)} ok / {int(fail)} fail")
            if isinstance(rem, (int, float)):
                parts.append(f"{int(rem)} left")
            if parts:
                base = row.get("activity") or "Running"
                if " ok / " not in str(base):
                    row["activity"] = base.split(" · ")[0] + " · " + " · ".join(parts)
        enriched.append(row)
    return enriched
