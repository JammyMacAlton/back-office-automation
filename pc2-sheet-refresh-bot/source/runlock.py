"""Single-run lock: logs/run.lock holds {pid, started}. A second launch sees it and exits ('already running').
The lock is stale (and taken over) if its pid is no longer running or it is older than lock_stale_hours."""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from .config import BOT_ROOT

log = logging.getLogger("pc2_sheet_refresh")
LOCK_FILE = BOT_ROOT / "logs" / "run.lock"


class AlreadyRunning(RuntimeError):
    pass


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5  # access denied => exists
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def acquire(stale_hours: float = 2, path: Path = LOCK_FILE, what: str = "run") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            info = _read(path)
            pid = int(info.get("pid") or 0)
            started = float(info.get("started_epoch") or 0) or path.stat().st_mtime
            age_h = (time.time() - started) / 3600.0
            if pid_alive(pid) and pid != os.getpid() and age_h < stale_hours:
                raise AlreadyRunning(
                    f"already running (pid {pid}, started {info.get('started') or '?'}, {age_h * 60:.0f} min ago, "
                    f"{info.get('what') or 'run'}) - this launch exits without touching Excel"
                )
            log.warning("Stale run.lock (pid %s alive=%s, age %.1fh) - taking it over", pid, pid_alive(pid), age_h)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds"),
                       "started_epoch": time.time(), "what": what}, fh)
        return path
    raise AlreadyRunning("could not take run.lock")


def release(path: Path = LOCK_FILE) -> None:
    try:
        if int(_read(path).get("pid") or 0) == os.getpid():
            path.unlink()
    except FileNotFoundError:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not remove %s: %s", path, exc)
