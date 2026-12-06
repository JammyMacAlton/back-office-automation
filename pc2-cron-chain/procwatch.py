#!/usr/bin/env python3
"""
PC2 Cron Chain - read-only look at OTHER bots on this PC (2026-10-17, Owner).  Stdlib only.

Why: on Sat 10/17 Clark Kent (Remove Processed Payments, started by hand in Command Center) finished at 10:28:43 and Command Center's
finish step ran its GLOBAL Chrome cleanup (it force-closes every chromedriver / automation Chrome on the PC). Auth Cron's 12 browsers died at
10:28:52 and 359 of its 1,398 loans were never attempted. The chain only scopes ITS OWN cleanup, so it cannot stop another app's.

This module only LOOKS (one Win32_Process listing); it never kills, stops or changes anything. Used by weekend.py (pre-flight WARN) and
weekend_watchdog.py (mid-run alert, once per incident).

A process is "foreign" (not the chain's) when it is
  * chromedriver.exe, or Command Center.exe, or a python/py process whose command line points into the Command Center folder
    (a bot run by hand / from Command Center),
  * and it is NOT the chain process or a descendant of it (the chain's refresh bot, bot_job_runner.py and their chromedrivers all are).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALLOW_IN_TESTS = False   # tests set this True after patching snapshot(); otherwise a unittest run never even looks at real processes

_SCRIPT = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | "
           "ConvertTo-Json -Compress")


def under_test() -> bool:
    return ("unittest" in sys.modules or "pytest" in sys.modules) and not ALLOW_IN_TESTS


def snapshot(timeout: int = 60) -> list[dict]:
    """[{ProcessId, ParentProcessId, Name, CommandLine}] for every process; [] when it cannot be read. Never raises."""
    try:
        import procsafe as PS   # 2026-10-23: windowless, and a timed-out PowerShell is ended with its own tree (no pile-up)
        cp = PS.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT], timeout=timeout)
        raw = (cp.stdout or "").strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return [d for d in data if isinstance(d, dict)]
    except Exception:  # noqa: BLE001
        return []


def descendants(procs: list[dict], roots) -> set[int]:
    """The roots themselves plus every process below them (by ParentProcessId)."""
    kids: dict[int, list[int]] = {}
    for p in procs:
        try:
            kids.setdefault(int(p.get("ParentProcessId") or 0), []).append(int(p.get("ProcessId") or 0))
        except (TypeError, ValueError):
            continue
    out, stack = set(), [int(r) for r in roots if r]
    while stack:
        pid = stack.pop()
        if pid in out:
            continue
        out.add(pid)
        stack.extend(kids.get(pid, []))
    return out


def _norm(s) -> str:
    return str(s or "").replace("/", "\\").lower()


def foreign_bot_processes(procs: list[dict], chain_pids, hub_dist: str, me: int | None = None) -> list[dict]:
    """Processes that look like another Command Center bot / chromedriver and do not belong to the chain.
    [{pid, name, what}] sorted by pid. 'what' is a short, secret-free description (process name + the bot folder if the command line has one)."""
    mine = descendants(procs, list(chain_pids) + ([me] if me else []))
    hub = _norm(hub_dist).rstrip("\\")
    out = []
    for p in procs:
        try:
            pid = int(p.get("ProcessId") or 0)
        except (TypeError, ValueError):
            continue
        if not pid or pid in mine:
            continue
        name = str(p.get("Name") or "")
        low, cmd = name.lower(), _norm(p.get("CommandLine"))
        hit = False
        if low == "chromedriver.exe" or low == "command center.exe":
            hit = True
        elif low in ("python.exe", "pythonw.exe", "py.exe") and hub and hub in cmd:
            hit = True
        if not hit:
            continue
        what = name
        if hub and hub in cmd:
            rest = cmd.split(hub, 1)[1].lstrip("\\")
            parts = rest.split("\\")
            if len(parts) >= 2 and parts[0] == "bots":
                what += f" ({parts[1]})"
        out.append({"pid": pid, "name": name, "what": what})
    return sorted(out, key=lambda d: d["pid"])


def describe(found: list[dict], limit: int = 6) -> str:
    items = [f"{d['what']} pid {d['pid']}" for d in found[:limit]]
    more = len(found) - len(items)
    return "; ".join(items) + (f"; +{more} more" if more > 0 else "")


STRICT_TRIES = 3          # 2026-10-23 review fix #1: strict looks retry before answering "could not check"
STRICT_WAIT_S = 15
_strict_sleep = None      # tests may inject


def foreign_now(chain_pids, hub_dist: str, snap=None, strict: bool = False) -> list[dict] | None:
    """Convenience: look now. [] under unittest (unless a test opted in) so the existing suites never touch real processes.
    strict=True (pre-flight): a full process list is never empty, so an empty snapshot means it could not be read - retried, then
    None = 'could not check' (was silently [] = 'none'). strict=False keeps the old [] for the watchdog."""
    if under_test():
        return []
    tries = STRICT_TRIES if strict else 1
    procs: list[dict] = []
    for i in range(tries):
        procs = snap() if snap else snapshot()
        if procs:
            break
        if i < tries - 1:
            import time
            (_strict_sleep or time.sleep)(STRICT_WAIT_S)
    if strict and not procs:
        return None
    return foreign_bot_processes(procs, chain_pids, hub_dist, os.getpid())
