"""Best-effort cleanup of Selenium leftovers (chromedriver + orphaned bot Chrome) after Stop.

Scoped cleanup (2026-10-30): only chromedriver / Chrome processes that belong
to THIS Command Center process (or the bot worker calling it) are closed.
Other scripts' chromedrivers (fresh_scrape.py, ad-hoc lookups, another tool's
Selenium) and Owner's own Chrome are never touched. The old machine-wide
``taskkill /IM chromedriver.exe`` is gone.

A process counts as ours when:
  1. its parent chain reaches the calling process (hub, or the bot worker), or
  2. it is an orphaned chromedriver whose dead parent PID was a Command Center /
     bot process recorded in the local owner ledger, and it started after that
     process did (covers drivers left behind by a crashed/closed hub), or
  3. it is an orphaned Chrome browser whose --user-data-dir lives inside this
     hub folder (bots' ``_chrome_profiles``).
Anything else is left alone, even if it carries Selenium automation flags.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_CHROME_PROFILE_DIRNAME = "_chrome_profiles"
_DRIVER_NAME = "chromedriver.exe"
_CHROME_NAME = "chrome.exe"
_LEDGER_MAX = 40
_MAX_DEPTH = 64

# Hub root: <hub>/command_center/cleanup.py -> <hub>. In the frozen exe the
# module sits in <dist>/_internal, so this resolves to <dist> (the dist hub).
_HUB_ROOT = Path(__file__).resolve().parent.parent

_PROBE_SCRIPT = """
$ErrorActionPreference = 'SilentlyContinue'
@(Get-CimInstance Win32_Process | ForEach-Object {
    $cl = $null
    if ($_.Name -eq 'chrome.exe' -or $_.Name -eq 'chromedriver.exe') { $cl = $_.CommandLine }
    $cd = ''
    if ($_.CreationDate) { $cd = $_.CreationDate.ToUniversalTime().ToString('o') }
    [pscustomobject]@{ pid = [int]$_.ProcessId; ppid = [int]$_.ParentProcessId; name = [string]$_.Name; cmd = $cl; created = $cd }
}) | ConvertTo-Json -Depth 3 -Compress
"""


def _run_powershell(script: str, timeout: int = 20) -> str:
    """Base64-encode the script so quoting never survives the shell boundary."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return (completed.stdout or "").strip()


def _snapshot() -> list[dict]:
    """Every process on the PC: pid, ppid, name, cmd (chrome/driver only), created (UTC ISO)."""
    raw = _run_powershell(_PROBE_SCRIPT, timeout=30)
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        data = [data]
    out: list[dict] = []
    for row in data or []:
        try:
            out.append(
                {
                    "pid": int(row.get("pid") or 0),
                    "ppid": int(row.get("ppid") or 0),
                    "name": str(row.get("name") or ""),
                    "cmd": str(row.get("cmd") or ""),
                    "created": str(row.get("created") or ""),
                }
            )
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def _parse_time(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _norm_path(value: str) -> str:
    return str(value or "").strip().strip('"').replace("/", "\\").rstrip("\\").lower()


_USER_DATA_DIR_RE = re.compile(r'--user-data-dir=(?:"([^"]+)"|(\S+))', re.IGNORECASE)


def _user_data_dir(cmdline: str) -> str:
    m = _USER_DATA_DIR_RE.search(cmdline or "")
    if not m:
        return ""
    return m.group(1) or m.group(2) or ""


def _is_hub_profile(cmdline: str, hub_root) -> bool:
    """True only when Chrome's --user-data-dir sits inside this hub folder."""
    udd = _norm_path(_user_data_dir(cmdline))
    root = _norm_path(str(hub_root or ""))
    if not udd or not root:
        return False
    return udd == root or udd.startswith(root + "\\")


def _is_browser_root(proc: dict) -> bool:
    # Renderers / GPU helpers carry --type=; killing the browser root with /T
    # takes them along, so only the root is ever targeted.
    return proc.get("name", "").lower() == _CHROME_NAME and "--type=" not in (proc.get("cmd") or "")


def select_owned(
    procs: list[dict],
    root_pids,
    hub_root=None,
    ledger: list[dict] | None = None,
) -> tuple[list[int], list[int], int]:
    """
    Pure selection (no side effects) so it can be unit-tested with fake tables.

    Returns (driver_pids, browser_pids, foreign_count). ``foreign_count`` is the
    number of chromedriver / Chrome browser roots deliberately left alone.
    """
    by_pid = {int(p["pid"]): p for p in procs if p.get("pid")}
    roots = {int(r) for r in (root_pids or []) if r}
    ledger_map: dict[int, object] = {}
    for entry in ledger or []:
        try:
            ledger_map[int(entry.get("pid") or 0)] = _parse_time(entry.get("created") or "")
        except (TypeError, ValueError, AttributeError):
            continue

    def descends_from_root(pid: int) -> bool:
        seen: set[int] = set()
        cur = by_pid.get(pid)
        depth = 0
        while cur is not None and depth < _MAX_DEPTH:
            parent = int(cur.get("ppid") or 0)
            if parent in seen or parent == 0 or parent == int(cur.get("pid") or 0):
                return False
            nxt = by_pid.get(parent)
            # Windows reuses PIDs: a "parent" born after its child is not the parent.
            if nxt is not None:
                child_t = _parse_time(cur.get("created") or "")
                parent_t = _parse_time(nxt.get("created") or "")
                if child_t and parent_t and parent_t > child_t:
                    return False
            if parent in roots:
                return True
            seen.add(parent)
            cur = nxt
            depth += 1
        return False

    def orphan_of_ledger(proc: dict) -> bool:
        parent = int(proc.get("ppid") or 0)
        if not parent or parent in by_pid or parent not in ledger_map:
            return False
        owner_t = ledger_map.get(parent)
        own_t = _parse_time(proc.get("created") or "")
        if owner_t is None or own_t is None:
            return False
        return own_t >= owner_t

    drivers: list[int] = []
    foreign = 0
    for pid, proc in by_pid.items():
        if proc.get("name", "").lower() != _DRIVER_NAME:
            continue
        if pid in roots:
            continue
        if descends_from_root(pid) or orphan_of_ledger(proc):
            drivers.append(pid)
        else:
            foreign += 1

    driver_set = set(drivers)
    browsers: list[int] = []
    for pid, proc in by_pid.items():
        if not _is_browser_root(proc) or pid in roots:
            continue
        parent = int(proc.get("ppid") or 0)
        if parent in driver_set:
            continue  # closed with its driver (/T)
        orphan = parent not in by_pid
        if descends_from_root(pid) or (orphan and _is_hub_profile(proc.get("cmd") or "", hub_root)):
            browsers.append(pid)
        else:
            foreign += 1
    return sorted(drivers), sorted(browsers), foreign


def _ledger_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "CommandCenter" / "chrome_owner_ledger.json"


def _load_ledger() -> list[dict]:
    try:
        data = json.loads(_ledger_path().read_text(encoding="utf-8"))
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _remember_owner(pid: int, procs: list[dict]) -> list[dict]:
    """Record this process (PID + start time) so its orphaned drivers can be found later."""
    ledger = _load_ledger()
    created = ""
    for p in procs:
        if int(p.get("pid") or 0) == pid:
            created = p.get("created") or ""
            break
    if not created:
        return ledger
    if not any(int(e.get("pid") or 0) == pid and e.get("created") == created for e in ledger):
        ledger = [e for e in ledger if int(e.get("pid") or 0) != pid]
        ledger.append({"pid": pid, "created": created})
        ledger = ledger[-_LEDGER_MAX:]
        try:
            path = _ledger_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(ledger), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return ledger


def _no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _taskkill(pid: int) -> bool:
    try:
        completed = subprocess.run(
            ["taskkill", "/F", "/PID", str(pid), "/T"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            creationflags=_no_window(),
        )
        return completed.returncode == 0
    except Exception:  # noqa: BLE001
        return False


_CC_PROBE_SCRIPT = """
$ErrorActionPreference = 'SilentlyContinue'
@(Get-CimInstance Win32_Process -Filter "Name='Command Center.exe'" |
    Select-Object -ExpandProperty ProcessId) |
    ConvertTo-Json -Compress
"""


def kill_other_command_center_processes() -> dict:
    """Close duplicate Command Center.exe windows on this PC (never the current PID)."""
    if sys.platform != "win32":
        return {
            "ok": True,
            "killed": 0,
            "skipped": 0,
            "detail": "skip (non-Windows)",
        }

    my_pid = os.getpid()
    raw = _run_powershell(_CC_PROBE_SCRIPT, timeout=15)
    if not raw:
        return {"ok": True, "killed": 0, "skipped": 0, "detail": "no processes found"}

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": True, "killed": 0, "skipped": 0, "detail": "probe parse failed"}

    if isinstance(data, int):
        pids = [data]
    elif isinstance(data, list):
        pids = [int(p) for p in data]
    else:
        pids = []

    killed = 0
    skipped = 0
    for pid in pids:
        if pid == my_pid:
            skipped += 1
            continue
        if _taskkill(pid):
            killed += 1
        else:
            skipped += 1

    return {
        "ok": True,
        "killed": killed,
        "skipped": skipped,
        "detail": f"kept PID {my_pid}",
    }


def kill_chromedriver_leftovers(owner_pids=None) -> dict:
    """
    Close Chrome / chromedriver started by this Command Center (or bot worker) only.

    ``owner_pids`` defaults to the calling process. Foreign chromedrivers and
    personal Chrome windows are never closed; see the module docstring.
    """
    if sys.platform != "win32":
        return {
            "ok": True,
            "killed": False,
            "browsers_closed": 0,
            "drivers_closed": 0,
            "foreign_skipped": 0,
            "detail": "skip (non-Windows)",
            "message": "Cleanup skipped (non-Windows)",
        }

    my_pid = os.getpid()
    roots = {int(p) for p in (owner_pids or []) if p} or {my_pid}
    roots.add(my_pid)
    try:
        procs = _snapshot()
        ledger = _remember_owner(my_pid, procs)
        drivers, browsers, foreign = select_owned(procs, roots, _HUB_ROOT, ledger)
    except Exception as exc:  # noqa: BLE001
        # No snapshot = no proof of ownership, so nothing is killed.
        return {
            "ok": False,
            "killed": False,
            "browsers_closed": 0,
            "drivers_closed": 0,
            "foreign_skipped": 0,
            "detail": f"process scan failed: {exc}",
            "message": "Chrome cleanup skipped (process scan failed)",
        }

    drivers_closed = sum(1 for pid in drivers if _taskkill(pid))
    browsers_closed = sum(1 for pid in browsers if _taskkill(pid))
    failed = (len(drivers) - drivers_closed) + (len(browsers) - browsers_closed)

    parts = []
    if drivers_closed:
        parts.append(f"{drivers_closed} chromedriver{'s' if drivers_closed != 1 else ''}")
    if browsers_closed:
        parts.append(f"{browsers_closed} bot Chrome window{'s' if browsers_closed != 1 else ''}")
    if parts:
        message = "Closed " + " + ".join(parts)
    else:
        message = "Cleanup ran - no leftover bot browsers"
    if foreign:
        message += f" (left {foreign} other Chrome/driver process{'es' if foreign != 1 else ''} alone)"

    detail = (
        f"owner={sorted(roots)} drivers={drivers} browsers={browsers} "
        f"foreign_skipped={foreign} failed={failed}"
    )
    return {
        "ok": failed == 0,
        "killed": bool(drivers_closed or browsers_closed),
        "browsers_closed": browsers_closed,
        "drivers_closed": drivers_closed,
        "foreign_skipped": foreign,
        "detail": detail,
        "message": message if failed == 0 else "Cleanup finished with warnings",
    }


def emit_chrome_cleanup(emit) -> None:
    """Clear leftover bot browsers after a job finishes. Safe to call from adapters."""
    try:
        cleanup = kill_chromedriver_leftovers()
        if emit:
            emit(
                {
                    "type": "log",
                    "message": cleanup.get("message") or "Chrome/chromedriver cleared",
                }
            )
    except Exception as exc:  # noqa: BLE001
        if emit:
            try:
                emit({"type": "log", "message": f"Chrome cleanup skipped: {exc}"})
            except Exception:
                pass
