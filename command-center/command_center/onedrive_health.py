"""Keep OneDrive syncing the Fleet folders, and say so when it is not.

Every computer reaches the hub only through OneDrive. When the OneDrive client
stalls it keeps reporting "Backed up and synced" while it has stopped noticing
changes (2026-10-05: the hub's own client froze for 90 minutes, so Operator B and
Operator C looked idle all through a run). Nothing in Command Center noticed.

Three jobs, all best-effort and never raising:

* check_heartbeat_sync(): is this PC's own heartbeat actually being uploaded?
  OneDrive marks a file it has processed as a cloud placeholder (the
  REPARSE_POINT attribute). A heartbeat rewritten every few seconds that never
  regains the mark for STALL_SEC means the client has stopped processing. The
  check only arms itself once the folder has shown the mark at least once, so a
  PC whose Fleet folder is not OneDrive-managed is never touched.
* restart_onedrive(): what an operator would do by hand -- `/shutdown`, then
  relaunch in the background. Rate limited per PC.
* pin_folders() / cleanup_fleet(): keep Fleet files local ("Always keep on this
  device", so a read can never block on a cloud-only placeholder) and remove the
  OneDrive conflict copies and old RPC files that pile up and can jam sync.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
STALL_SEC = 5 * 60            # heartbeat never marked uploaded for this long = stalled
RESTART_COOLDOWN_SEC = 30 * 60
RESTARTS_PER_DAY = 4
RESTART_GRACE_SEC = 10 * 60   # after a restart, give the rescan this long before re-judging
CONFLICT_MIN_AGE_SEC = 30 * 60
RPC_FILE_MAX_AGE_SEC = 24 * 60 * 60
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_lock = threading.Lock()
_state: dict[str, Any] = {
    "state": "unknown",          # ok | catching_up | stalled | restarting | not_onedrive | unknown
    "armed": False,              # folder has shown OneDrive's synced mark at least once
    "unsynced_since": None,      # monotonic seconds
    "last_synced_at": None,      # wall clock iso
    "last_restart_at": None,     # wall clock iso
    "_last_restart_mono": None,
    "restarts_today": 0,
    "_restart_day": "",
    "message": "",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _attrs(path: Path) -> int | None:
    try:
        return int(getattr(os.stat(path), "st_file_attributes", 0))
    except OSError:
        return None


def _is_synced(path: Path) -> bool | None:
    a = _attrs(path)
    if a is None:
        return None
    return bool(a & FILE_ATTRIBUTE_REPARSE_POINT)


def _folder_is_onedrive(folder: Path) -> bool:
    """True once any file in the folder carries OneDrive's placeholder mark."""
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    a = entry.stat(follow_symlinks=False).st_file_attributes  # type: ignore[attr-defined]
                except (OSError, AttributeError):
                    continue
                if a & FILE_ATTRIBUTE_REPARSE_POINT:
                    return True
    except OSError:
        return False
    return False


def status() -> dict[str, Any]:
    """Public snapshot for the UI (no private keys)."""
    with _lock:
        out = {k: v for k, v in _state.items() if not k.startswith("_")}
        since = _state.get("unsynced_since")
    out["unsynced_for_sec"] = max(0, int(time.monotonic() - since)) if since else 0
    return out


def _onedrive_exe() -> Path | None:
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "OneDrive" / "OneDrive.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Microsoft OneDrive" / "OneDrive.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft OneDrive" / "OneDrive.exe",
    ]
    for c in candidates:
        if str(c).strip() and c.is_file():
            return c
    return None


def _onedrive_running() -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq OneDrive.exe", "/NH"],
            capture_output=True, text=True, timeout=10, creationflags=_NO_WINDOW,
        ).stdout
        return "onedrive.exe" in out.casefold()
    except (OSError, subprocess.SubprocessError):
        return False


def restart_onedrive(reason: str = "") -> dict[str, Any]:
    """Shut OneDrive down cleanly and start it again in the background.

    Same as Quit OneDrive + reopen. Only ever touches this PC's own OneDrive
    client; bots keep running (they write to local disk regardless).
    """
    if sys.platform != "win32":
        return {"ok": False, "error": "not Windows"}
    exe = _onedrive_exe()
    if exe is None:
        return {"ok": False, "error": "OneDrive.exe not found"}
    try:
        subprocess.run([str(exe), "/shutdown"], timeout=60, creationflags=_NO_WINDOW,
                       capture_output=True)
    except (OSError, subprocess.SubprocessError) as exc:
        _LOG.warning("OneDrive /shutdown failed: %s", exc)
    for _ in range(30):
        if not _onedrive_running():
            break
        time.sleep(1.0)
    try:
        subprocess.Popen([str(exe), "/background"], creationflags=_NO_WINDOW,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    except OSError as exc:
        return {"ok": False, "error": f"relaunch failed: {exc}"}
    _LOG.warning("OneDrive restarted by Command Center (%s)", reason or "stall")
    return {"ok": True}


def _maybe_restart() -> None:
    with _lock:
        today = datetime.now().strftime("%Y-%m-%d")
        if _state["_restart_day"] != today:
            _state["_restart_day"] = today
            _state["restarts_today"] = 0
        last = _state.get("_last_restart_mono")
        if last is not None and time.monotonic() - last < RESTART_COOLDOWN_SEC:
            return
        if _state["restarts_today"] >= RESTARTS_PER_DAY:
            _state["state"] = "stalled"
            _state["message"] = (
                "OneDrive is not syncing on this PC and automatic restarts did not fix it. "
                "Click the OneDrive icon and check for errors or sign-in prompts."
            )
            return
        _state["state"] = "restarting"
        _state["message"] = "OneDrive stopped syncing on this PC - restarting it automatically."
        _state["_last_restart_mono"] = time.monotonic()
        _state["last_restart_at"] = _now_iso()
        _state["restarts_today"] += 1

    def run() -> None:
        result = restart_onedrive("heartbeat not uploaded for %d min" % (STALL_SEC // 60))
        with _lock:
            # give the post-restart rescan time before judging again
            _state["unsynced_since"] = time.monotonic() + (RESTART_GRACE_SEC - STALL_SEC)
            if not result.get("ok"):
                _state["state"] = "stalled"
                _state["message"] = (
                    "OneDrive is not syncing on this PC and could not be restarted "
                    f"({result.get('error')}). Open OneDrive and check it."
                )

    threading.Thread(target=run, name="onedrive-restart", daemon=True).start()


def check_heartbeat_sync(heartbeat_path: Path) -> dict[str, Any]:
    """Call every ~30s with this PC's own primary heartbeat file. Never raises."""
    try:
        folder = heartbeat_path.parent
        with _lock:
            armed = _state["armed"]
        if not armed:
            if _folder_is_onedrive(folder):
                with _lock:
                    _state["armed"] = True
            else:
                with _lock:
                    _state["state"] = "not_onedrive"
                    _state["message"] = ""
                return status()
        synced = _is_synced(heartbeat_path)
        if synced is None:
            return status()
        if synced:
            with _lock:
                _state["unsynced_since"] = None
                _state["last_synced_at"] = _now_iso()
                _state["state"] = "ok"
                _state["message"] = ""
            return status()
        stalled = False
        with _lock:
            if _state["unsynced_since"] is None:
                _state["unsynced_since"] = time.monotonic()
            waited = time.monotonic() - _state["unsynced_since"]
            if waited >= STALL_SEC:
                stalled = True
            elif _state["state"] not in {"restarting", "stalled"}:
                _state["state"] = "catching_up" if waited >= 60 else "ok"
        if stalled:
            _maybe_restart()
    except Exception:  # noqa: BLE001 - health check must never hurt the app
        _LOG.debug("check_heartbeat_sync failed", exc_info=True)
    return status()


def pin_folders(folders: list[Path]) -> None:
    """Mark Fleet folders "Always keep on this device" (attrib +P -U). Background."""
    if sys.platform != "win32":
        return

    def run() -> None:
        for folder in folders:
            try:
                if not folder.is_dir():
                    continue
                subprocess.run(
                    ["attrib", "+P", "-U", str(folder), "/S", "/D"],
                    timeout=120, capture_output=True, creationflags=_NO_WINDOW,
                )
                subprocess.run(
                    ["attrib", "+P", "-U", str(folder)],
                    timeout=30, capture_output=True, creationflags=_NO_WINDOW,
                )
            except (OSError, subprocess.SubprocessError):
                _LOG.debug("pin failed: %s", folder, exc_info=True)

    threading.Thread(target=run, name="fleet-pin", daemon=True).start()


def _is_conflict_stem(stem: str) -> bool:
    try:
        from publish_sync import is_fleet_conflict_hostname
    except ImportError:
        from command_center.publish_sync import is_fleet_conflict_hostname  # type: ignore[no-redef]
    return is_fleet_conflict_hostname(stem)


def cleanup_fleet(folders: list[Path]) -> dict[str, int]:
    """Remove OneDrive conflict copies and stale RPC files. Hub only.

    Deleting never needs to download a cloud-only placeholder, so this cannot
    block the way reading those files does.
    """
    removed = {"conflicts": 0, "rpc": 0}
    now = time.time()

    def old(p: Path, age: float) -> bool:
        try:
            return now - p.stat().st_mtime > age
        except OSError:
            return False

    def rm(p: Path, key: str) -> None:
        try:
            p.unlink()
            removed[key] += 1
        except OSError:
            pass

    for fleet in folders:
        if not fleet.is_dir():
            continue
        # heartbeat conflict copies, e.g. HUB-PC-PRIV-PC3.json
        for p in fleet.glob("*.json"):
            if _is_conflict_stem(p.stem) and old(p, CONFLICT_MIN_AGE_SEC):
                rm(p, "conflicts")
        # telemetry conflict copies of state.json, e.g. Telemetry/PRIV-PC3/state-HUB-PC-3.json
        tel = fleet / "Telemetry"
        if tel.is_dir():
            for host in tel.iterdir():
                if not host.is_dir():
                    continue
                for p in host.glob("state-*.json"):
                    if old(p, CONFLICT_MIN_AGE_SEC):
                        rm(p, "conflicts")
        # RPC requests/answers nobody will ever read (requests expire after 15 min)
        for sub in ("Requests", "Responses"):
            base = fleet / sub
            if base.is_dir():
                for p in base.rglob("*.json"):
                    if old(p, RPC_FILE_MAX_AGE_SEC):
                        rm(p, "rpc")
    if removed["conflicts"] or removed["rpc"]:
        _LOG.info("fleet cleanup removed %s", removed)
    return removed
