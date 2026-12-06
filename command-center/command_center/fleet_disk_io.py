"""Shared fleet disk I/O — local-first writes, per-destination timeouts, one worker thread."""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

try:
    from publish_sync import this_copy_fleet_dir
except ImportError:
    from command_center.publish_sync import this_copy_fleet_dir  # type: ignore[no-redef]

_LOG = logging.getLogger(__name__)

DEST_WRITE_TIMEOUT_SEC = 8.0
IO_QUEUE_MAX = 500
TELEMETRY_STALL_SEC = 75
TELEMETRY_FRESH_SEC = 90

_io: "FleetDiskIO | None" = None


def get_fleet_disk_io() -> "FleetDiskIO":
    global _io
    if _io is None:
        _io = FleetDiskIO()
    return _io


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def partition_local_first(dirs: list[Path], root: Path | None = None) -> list[Path]:
    """Local dist Fleet folder first, then other roots (shared, admin mirror)."""
    base = root or hub_root()
    local_fleet = this_copy_fleet_dir(base).resolve()
    local: list[Path] = []
    remote: list[Path] = []
    seen: set[str] = set()
    for folder in dirs:
        key = str(folder).casefold()
        if key in seen:
            continue
        seen.add(key)
        if _under(folder, local_fleet):
            local.append(folder)
        else:
            remote.append(folder)
    return local + remote


def atomic_write_path(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def append_path(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


def run_with_timeout(fn: Callable[[], None], timeout: float, label: str) -> bool:
    if timeout <= 0:
        try:
            fn()
            return True
        except OSError:
            _LOG.debug("fleet io failed: %s", label, exc_info=True)
            return False
    done = threading.Event()
    err: list[BaseException] = []

    def worker() -> None:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001
            err.append(exc)
        finally:
            done.set()

    t = threading.Thread(target=worker, name="fleet-io-dest", daemon=True)
    t.start()
    if not done.wait(timeout=timeout):
        _LOG.warning("fleet io timeout (%ss): %s", timeout, label)
        return False
    if err:
        _LOG.debug("fleet io failed: %s", label, exc_info=True)
        return False
    return True


class FleetDiskIO:
    """Process-wide queue for telemetry, heartbeat, and RPC-adjacent fleet writes."""

    def __init__(self) -> None:
        self._q: queue.Queue[Any] = queue.Queue(maxsize=IO_QUEUE_MAX)
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_io_ok_at = time.monotonic()
        self._last_dest = ""
        self._stall_episode = False
        self._stall_context: dict[str, Any] = {
            "run_active": lambda: False,
            "counters": lambda: {},
            "run_id": lambda: None,
            "control_log_path": lambda: None,
        }
        self._watchdog: threading.Thread | None = None

    def set_stall_context(self, **kwargs: Any) -> None:
        with self._lock:
            self._stall_context.update(kwargs)

    def _ensure_thread(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="fleet-disk-io", daemon=True)
        self._thread.start()
        if self._watchdog is None or not self._watchdog.is_alive():
            self._watchdog = threading.Thread(
                target=self._stall_watchdog, name="fleet-io-stall-watch", daemon=True
            )
            self._watchdog.start()

    def enqueue(self, fn: Callable[[], None], *, drop_if_full: bool = False) -> bool:
        try:
            self._q.put_nowait(fn)
        except queue.Full:
            if drop_if_full:
                return False
            try:
                self._q.get_nowait()
                self._q.task_done()  # dropped job will never run; keep drain_sync's count right
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(fn)
            except queue.Full:
                return False
        self._ensure_thread()
        self._wake.set()
        return True

    def enqueue_atomic_multidest(
        self,
        host_dirs: list[Path],
        filename: str,
        text: str,
        *,
        root: Path | None = None,
    ) -> None:
        ordered = partition_local_first(host_dirs, root)

        def job() -> None:
            self._last_dest = ""
            for i, folder in enumerate(ordered):
                path = folder / filename
                label = str(path)
                self._last_dest = label
                timeout = 0.0 if i == 0 else DEST_WRITE_TIMEOUT_SEC

                def do_write(p: Path = path) -> None:
                    atomic_write_path(p, text)

                if run_with_timeout(do_write, timeout, label):
                    self._mark_io_ok()

        self.enqueue(job)

    def enqueue_append_multidest(
        self,
        host_dirs: list[Path],
        rel: Path,
        line: str,
        *,
        root: Path | None = None,
    ) -> None:
        ordered = partition_local_first(host_dirs, root)

        def job() -> None:
            for i, folder in enumerate(ordered):
                path = folder / rel
                label = str(path)
                self._last_dest = label
                timeout = 0.0 if i == 0 else DEST_WRITE_TIMEOUT_SEC

                def do_append(p: Path = path) -> None:
                    append_path(p, line)

                if run_with_timeout(do_append, timeout, label):
                    self._mark_io_ok()

        self.enqueue(job)

    def enqueue_heartbeat_files(self, fleet_dirs: list[Path], hostname: str, text: str) -> None:
        ordered = partition_local_first(fleet_dirs)

        def job() -> None:
            for i, folder in enumerate(ordered):
                path = folder / f"{hostname}.json"
                label = str(path)
                self._last_dest = label
                timeout = 0.0 if i == 0 else DEST_WRITE_TIMEOUT_SEC

                def do_write(p: Path = path) -> None:
                    atomic_write_path(p, text)

                if run_with_timeout(do_write, timeout, label):
                    self._mark_io_ok()

        self.enqueue(job)

    def mark_io_ok(self) -> None:
        self._mark_io_ok()

    def _mark_io_ok(self) -> None:
        self._last_io_ok_at = time.monotonic()
        self._stall_episode = False

    def _stall_watchdog(self) -> None:
        while True:
            time.sleep(15.0)
            try:
                ctx = self._stall_context
                if not ctx["run_active"]():
                    continue
                idle = time.monotonic() - self._last_io_ok_at
                if idle < TELEMETRY_STALL_SEC:
                    continue
                if self._stall_episode:
                    continue
                self._stall_episode = True
                log_path_fn = ctx.get("control_log_path")
                log_path = log_path_fn() if callable(log_path_fn) else None
                if not log_path:
                    continue
                record = {
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "type": "telemetry_stalled",
                    "run_id": ctx["run_id"]() if callable(ctx.get("run_id")) else None,
                    "last_counters": ctx["counters"]() if callable(ctx.get("counters")) else {},
                    "queue_depth": self._q.qsize(),
                    "last_dest": self._last_dest,
                    "idle_sec": round(idle, 1),
                }
                line = json.dumps(record, ensure_ascii=False) + "\n"
                try:
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    with log_path.open("a", encoding="utf-8") as fh:
                        fh.write(line)
                except OSError:
                    _LOG.debug("telemetry_stalled log failed", exc_info=True)
                _LOG.warning(
                    "telemetry_stalled run_id=%s idle=%.0fs queue=%s dest=%s",
                    record.get("run_id"),
                    idle,
                    record.get("queue_depth"),
                    self._last_dest,
                )
            except Exception:
                _LOG.debug("stall watchdog error", exc_info=True)

    def _loop(self) -> None:
        while True:
            try:
                fn = self._q.get(timeout=0.2)
            except queue.Empty:
                fn = None
            if fn is not None:
                try:
                    fn()
                except Exception:
                    _LOG.debug("fleet disk io job failed", exc_info=True)
                finally:
                    self._q.task_done()
            self._wake.wait(timeout=0)
            self._wake.clear()

    def drain_sync(self, timeout: float = 30.0) -> None:
        """Wait until every queued write has FINISHED, not just been picked up.

        Checking q.empty() returned while the last job was still writing, so the
        "closed" heartbeat on app exit could be cut off mid-write.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._q.unfinished_tasks == 0:
                return
            time.sleep(0.05)

    def queue_depth(self) -> int:
        return self._q.qsize()


def probe_fleet_paths(
    telemetry_dirs: list[Path],
    heartbeat_dirs: list[Path],
    hostname: str,
) -> dict[str, Any]:
    """Read-back ages after start — for control_log diagnostics."""
    probes: list[dict[str, Any]] = []

    def probe_one(label: str, folder: Path, rel: Path) -> None:
        path = folder / rel
        entry: dict[str, Any] = {
            "label": label,
            "path": str(path),
            "exists": path.is_file(),
            "shared_drive": "data shared drive" in str(path).casefold(),
        }
        if path.is_file():
            try:
                entry["mtime_age_sec"] = round(time.time() - path.stat().st_mtime, 1)
            except OSError:
                entry["mtime_age_sec"] = None
        probes.append(entry)

    if telemetry_dirs:
        probe_one("telemetry_local", telemetry_dirs[0], Path("state.json"))
    for i, folder in enumerate(heartbeat_dirs[:3]):
        probe_one(f"heartbeat_{i}", folder, Path(f"{hostname}.json"))
    return {"probes": probes, "hostname": hostname}
