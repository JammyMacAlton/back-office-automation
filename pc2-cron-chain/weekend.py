#!/usr/bin/env python3
"""
PC2 Cron Chain - WEEKEND PROFILE (Sat + Sun), built 2026-10-15 for Owner (HUB-PC).

    refresh Test PC2 -> PrivateCompany2 Collection Cron  (off 'privatecompany2 Cron')  -> wait until finished
    refresh Test PC2 -> Auth Cron Bot          (off 'Auth Cron')   -> wait until finished

NOT in this profile: Auth Inhouse Cron, the chain's ITA step, the 5% Auth Inhouse reject check, dialers, PrivateCompany7.
The weekday chain (chain.py main()) is untouched; this file only REUSES chain.py's refresh / export / locate / run_bot
code, so a bot is started exactly the way the weekday chain starts it.

SAFETY
  * Own switches: LIVE only when config.json profiles.weekend.real_start AND both profiles.weekend.bots.<id>.real_start
    are true (and --dry-run is not given). Ships with all of them false = PRACTICE (logs WOULD START, starts nothing).
  * AUTO-RESUME (2026-10-15 late): a REFRESH that failed before it pasted anything (pre-flight + downloads only, no Save) is repeated
    by this same process after profiles.weekend.auto_resume.wait_minutes (20), at most max_resumes_per_run (2) times, never after the
    cutoff time and never for a step whose bot already started. PrivateCompany3BOB needs one update a day: if the PrivateCompany3 export fails but a saved
    PrivateCompany3BOB paste from today exists, the refresh is re-run with --skip-privatecompany3 (chain.run_refresh_resilient). Everything else still stops.
  * Any other failure = HARD STOP. A bot run is NEVER retried automatically. Finished steps are remembered (state\\progress_*)
    so a hand-started second run resumes at the step that did not finish; a bot that was started but did not finish
    is NOT started again unless Owner passes --override-lock after checking its results.
  * One run per day per mode (daily lock). Practice runs use their own lock kind and never block a live run.
  * Alerts: one email to Owner only (Bot_Report SMTP, same channel as S.D.I.R's failure notice) - live runs only.
    PLUS SMS (2026-10-16, sms_notify.py): started / refresh done / each cron started + finished (row counts) / PASS summary / any stop or failure /
    refresh-retry wait, to the Command Center's Twilio notify list (read at send time from the Command Center's own settings,
    profiles.weekend.notify.sms). Live runs only (practice logs WOULD TEXT); a failed text never stops or slows the chain.
UNATTENDED SAFEGUARDS (2026-10-15): self-cleanup of stale flags/locks at start, a bounded pause in scheduled runs, WHAT_HAPPENED.txt on every
exit path (pass/fail/stop/crash/interrupt, with an atexit fallback), and weekend_watchdog.py for the cases no process can report (kill/reboot).
Stdlib only. Never touches Excel directly (the refresh bot / read-only exporter do), never touches Chrome.
"""
from __future__ import annotations

import argparse
import atexit
import configparser
import copy
import csv
import json
import os
import re
import shutil
import signal
import smtplib
import sys
import time
from datetime import datetime
from email.mime.text import MIMEText
from pathlib import Path

import chain as C
import procwatch as PW
import thresholds as T
import sms_notify as SMS

try:                         # 2026-11-30: alert emails from a PC that is not Owner's start with "[Ops Lead's PC] "
    import pc_label as _PCL
except Exception:  # noqa: BLE001
    _PCL = None
import weekend_safeguards as S

OWNER_EMAIL = "owner@example.com"   # every alert goes to Owner
# 2026-11-11 Owner: Manager is also copied on PROBLEM emails only. The only other address an alert can ever reach.
PROBLEM_CC_ALLOWED = {"manager@example.com"}
WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ----------------------------------------------------------------------------- profile + switches
def weekend_profile(cfg: dict) -> dict:
    prof = (cfg.get("profiles") or {}).get("weekend")
    if not isinstance(prof, dict) or not prof.get("chain"):
        raise C.ChainStop("config.json has no profiles.weekend (with a 'chain')")
    return prof


def effective_cfg(cfg: dict, prof: dict) -> dict:
    """A COPY of the config the shared chain.py code runs on: the weekend steps, and the weekend's OWN real_start
    switches (global + per bot) in place of the weekday ones. The weekday config on disk is never modified."""
    e = copy.deepcopy(cfg)
    e["real_start"] = bool(prof.get("real_start"))
    for bid, over in (prof.get("bots") or {}).items():
        base = dict(e["bots"].get(bid) or {})
        over = dict(over)
        if isinstance(over.get("job"), dict):   # merge, don't replace: the weekday job keys (headless, send_sms...) stay
            base["job"] = {**(base.get("job") or {}), **over.pop("job")}
        base.update(over)
        e["bots"][bid] = base
    e["chain"] = copy.deepcopy(prof["chain"])
    ar = copy.deepcopy(prof.get("auto_resume") or {})        # the weekend's OWN auto-resume settings (the weekday block is not used here)
    ar.setdefault("stop_resuming_after_hhmm", prof.get("latest_start_hhmm") or "11:00")
    e["auto_resume"] = ar
    return e


def is_live(prof: dict, args) -> bool:
    return bool(prof.get("real_start")) and not getattr(args, "dry_run", False)


def plan_for(ecfg: dict, steps: list[dict]) -> list[tuple[str, str]]:
    plan = []
    for step in steps:
        b = (ecfg.get("bots") or {}).get(step.get("bot"), {})
        name = b.get("name", step.get("bot"))
        if step.get("refresh_before", True):
            plan.append((f"{step['id']}_refresh", f"Refresh Test PC2 before {step['label']}"))
        plan += [(f"{step['id']}_export", f"Export '{step.get('sheet')}' to CSV + row checks"),
                 (f"{step['id']}_locate", f"Locate {name}"),
                 (f"{step['id']}_start", f"Start {name}"),
                 (f"{step['id']}_wait", f"Wait for {name} to finish")]
    return plan


# ----------------------------------------------------------------------------- read-only probes (patched in tests)
def excel_state() -> dict:
    """Process look only - NO Excel COM. {'running': bool, 'all_responding': bool, 'titles': [window titles], 'method': ...}.
    2026-10-23 (after the H: hang: PowerShell could not start, so the old PowerShell-only look timed out and the chain stopped):
    1. Python-native (no new process at all): Excel processes from the Windows process list + their XLMAIN windows
       (title, IsHungAppWindow - the same 'not responding' test Task Manager uses). Sends nothing to Excel.
    2. tasklist /v (windowless, 20 s limit)      3. the old PowerShell Get-Process look (40 s limit).
    The first one that answers wins; {'running': None, 'error': ...} only when all three fail."""
    errors = []
    for name, fn in (("native", _excel_native), ("tasklist", _excel_tasklist), ("powershell", _excel_powershell)):
        try:
            out = fn()
            out["method"] = name
            if errors:
                out["method_notes"] = errors
            return out
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:120]}")
    return {"running": None, "all_responding": None, "titles": [], "error": "; ".join(errors)}


def _excel_native() -> dict:
    if os.name != "nt":
        raise RuntimeError("not Windows")
    import ctypes
    from ctypes import wintypes
    import procsafe as PS

    procs = PS.process_list()
    if not procs:
        raise RuntimeError("Windows process list unavailable")
    pids = [p for p, _, n in procs if n.lower() == "excel.exe"]
    out = {"running": bool(pids), "all_responding": True, "titles": []}
    if not pids:
        return out
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.IsHungAppWindow.argtypes = [wintypes.HWND]
    want = set(pids)
    title: dict[int, str] = {}
    hung: set[int] = set()
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in want:
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(hwnd, cls, 64)
            if cls.value == "XLMAIN":
                n = u32.GetWindowTextLengthW(hwnd)
                buf = ctypes.create_unicode_buffer(n + 1)
                u32.GetWindowTextW(hwnd, buf, n + 1)   # reads the stored caption; never waits on a hung window
                if buf.value and not title.get(pid.value):
                    title[pid.value] = buf.value
                if u32.IsHungAppWindow(hwnd):
                    hung.add(pid.value)
        return True

    if not u32.EnumWindows(proto(cb), 0):
        raise RuntimeError("EnumWindows failed")
    for pid in pids:
        out["titles"].append(title.get(pid, ""))
        if pid in hung:
            out["all_responding"] = False
    return out


def _excel_tasklist() -> dict:
    import csv as _csv
    import io
    import procsafe as PS

    cp = PS.run(["tasklist", "/FI", "IMAGENAME eq EXCEL.EXE", "/V", "/FO", "CSV", "/NH"], timeout=20)
    if cp.returncode != 0:
        raise RuntimeError(f"tasklist exit {cp.returncode}")
    out = {"running": False, "all_responding": True, "titles": []}
    for row in _csv.reader(io.StringIO(cp.stdout or "")):
        if len(row) < 9 or row[0].lower() != "excel.exe":
            continue
        out["running"] = True
        t = row[8].strip()
        out["titles"].append("" if t.upper() == "N/A" else t)
        if row[5].strip().lower() == "not responding":
            out["all_responding"] = False
    return out


def _excel_powershell() -> dict:
    script = ("Get-Process excel -ErrorAction SilentlyContinue | "
              "ForEach-Object { '{0}|{1}' -f $_.Responding, $_.MainWindowTitle }")
    out = {"running": False, "all_responding": True, "titles": []}
    cp = C.ps_run(["-Command", script], timeout=40)
    for ln in (cp.stdout or "").splitlines():
        if "|" not in ln:
            continue
        resp, title = ln.split("|", 1)
        out["running"] = True
        out["titles"].append(title.strip())
        if resp.strip().lower() != "true":
            out["all_responding"] = False
    return out


EXCEL_RETRY_WAITS = (20, 40, 60)   # 2026-10-23: seconds between looks -> 4 looks, ~2 min of waiting (+ the looks; ~5 min worst case)
_excel_sleep = None                # tests may inject; None = time.sleep (and no real waiting under unittest/pytest)


def _describe_excel(ex: dict) -> str:
    if ex.get("running") is None:
        return f"could not look ({ex.get('error')})"
    if not ex.get("running"):
        return f"Excel is not running (by {ex.get('method')})"
    t = [x for x in ex.get("titles") or [] if x]
    return (f"Excel {'responding' if ex.get('all_responding') else 'NOT RESPONDING'}, window title(s) {t or ['(none)']} "
            f"(by {ex.get('method')})")


def excel_state_retry(log=None, waits=None) -> dict:
    """excel_state() up to len(waits)+1 times. Only a look that could not answer, or Excel 'not responding', is retried (a slow or
    briefly busy PC); 'not running' / a clear answer returns at once. Same answer shape + 'attempts'. Each look is logged."""
    waits = tuple(EXCEL_RETRY_WAITS if waits is None else waits)
    sleep = _excel_sleep or ((lambda s: None) if PW.under_test() else time.sleep)
    total = len(waits) + 1
    ex: dict = {}
    for i in range(total):
        t0 = time.time()
        ex = dict(excel_state())
        ex["attempts"] = i + 1
        transient = ex.get("running") is None or (ex.get("running") and not ex.get("all_responding"))
        if log is not None:
            (log.warn if transient else log.info)(f"Excel check look {i + 1} of {total} ({time.time() - t0:.1f}s): {_describe_excel(ex)}")
        if not transient or i == total - 1:
            return ex
        if log is not None:
            log.info(f"Excel check: waiting {waits[i]}s before looking again (the PC may just be slow)")
        sleep(waits[i])
    return ex


def workbook_owner_files(wb: Path) -> list[str]:
    """Excel's '~$...' owner file next to the workbook (exists while the workbook is open). Directory listing only."""
    out = []
    try:
        name = wb.name.lower()
        for f in wb.parent.glob("~$*"):
            tail = f.name[2:].lower()
            if len(tail) >= len(name) - 2 and name.endswith(tail):   # Excel drops the first 1-2 characters of long names
                out.append(f.name)
    except OSError:
        pass
    return out


def workbook_owner_name(wb: Path) -> str:
    """The user name Excel wrote into the '~$' owner file (who has the workbook open), '' if none or unreadable.
    Excel's layout: byte 0 = name length, then the name (ANSI). 2026-12-04: Owner's Excel held the SHARED Test PC2 overnight
    and Ops Lead's 5:05 pre-flight took that lock as 'open on this PC'."""
    for n in workbook_owner_files(wb):
        try:
            raw = (wb.parent / n).read_bytes()[:256]
        except OSError:
            continue
        if not raw:
            continue
        name = raw[1:1 + raw[0]].decode("cp1252", "replace").strip("\x00 ").strip()
        if name:
            return name
    return ""


def owner_is_this_user(owner: str, username: str | None = None) -> bool | None:
    """True/False = the owner file names this Windows user or not ('Ops Lead' vs <ops-user>); None = can't tell."""
    import re as _re
    me = _re.sub(r"[^a-z]", "", (username if username is not None else os.environ.get("USERNAME") or "").lower())
    o = _re.sub(r"[^a-z]", "", (owner or "").lower())
    if not me or not o:
        return None
    return o == me or me in o or o in me


def workbook_write_locked(wb: Path) -> bool:
    """True when something holds the workbook open for editing (Excel does; opening it again for write is refused).
    Opens the file for write access and closes it at once, writing nothing. Patched in tests."""
    try:
        with open(wb, "r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def bot_runner_processes(log=None) -> list[str] | None:
    """Any bot_job_runner.py already running (a second PrivateCompany2/Auth run on top of it would double-work the same loans).
    2026-10-23 review fix #1: None = could not check after retries + native fallback -> pre-flight STOPS (was [] = 'none')."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name like 'py%'\" | "
              "Where-Object { $_.CommandLine -match 'bot_job_runner\\.py' } | "
              "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }")
    return C.probe_retry(lambda: C.ps_lines(script), "Bot-runner", C.no_other_python_running, log)


def foreign_processes(chain_pid: int, ecfg: dict) -> list[dict] | None:
    """Other Command Center bots / chromedrivers on this PC that are not the chain's (read-only look, procwatch.py). Never raises.
    None = could not check (was [] = 'none')."""
    try:
        return PW.foreign_now([chain_pid], (ecfg.get("command_center") or {}).get("hub_dist", ""), strict=True)
    except Exception:  # noqa: BLE001
        return None


def free_gb(path: Path) -> float:
    return shutil.disk_usage(str(path)).free / (1024 ** 3)


# ----------------------------------------------------------------------------- pre-flight
def preflight(ecfg: dict, prof: dict, args, live: bool, log: "C.ChainLog", status: "C.ChainStatus") -> None:
    """Everything that can be checked BEFORE the first refresh, without touching Excel or Chrome. Collects every problem,
    then stops once (nothing has been refreshed, exported or started yet)."""
    status.now("Pre-flight checks (nothing is touched)...")
    log.step("PRE-FLIGHT")
    fails: list[str] = []

    def ok(msg):
        log.ok(f"pre-flight ok    {msg}")

    def warn(msg):
        log.warn(f"pre-flight WARN  {msg}")

    def bad(msg):
        fails.append(msg)
        log.fail(f"pre-flight FAIL  {msg}")

    now = datetime.now()
    wd = WEEKDAY_NAMES[now.weekday()]
    log.info(f"Mode: {'LIVE - bots WILL be started' if live else 'PRACTICE - nothing is started (WOULD START lines only)'}"
             f"   |   today is {wd} {now:%m/%d/%Y}   |   {'UNATTENDED (scheduler)' if args.unattended else 'started by hand/panel'}")

    # 1. which day
    if live and wd not in (prof.get("days") or ["Sat", "Sun"]):
        if args.any_day and C.is_owner():
            warn(f"today is {wd}: the weekend profile normally runs {prof.get('days')} only - allowed by --any-day (Owner)")
        else:
            bad(f"today is {wd}; a LIVE weekend run is only allowed on {prof.get('days')} (Owner can add --any-day)")
    else:
        ok(f"day {wd} ({'practice - any day is fine' if not live else 'weekend'})")

    # 2. scheduled run must not start late
    if args.unattended and prof.get("latest_start_hhmm"):
        hh, mm = (int(x) for x in str(prof["latest_start_hhmm"]).split(":"))
        if (now.hour, now.minute) > (hh, mm):
            bad(f"unattended start at {now:%H:%M} is after the {prof['latest_start_hhmm']} latest-start cutoff - not running")
        else:
            ok(f"start time {now:%H:%M} is before the {prof['latest_start_hhmm']} cutoff")

    # 3. switches: all-or-nothing in live mode
    bot_flags = {bid: bool((prof.get("bots") or {}).get(bid, {}).get("real_start")) for bid in (prof.get("bots") or {})}
    if live:
        off = [bid for bid, v in bot_flags.items() if not v]
        if off:
            bad(f"profiles.weekend.real_start is ON but bot switch(es) {off} are OFF - set both bots or neither (mixed = refused)")
        else:
            ok("live switches: profile + both bots are ON")
        if args.skip_refresh:
            bad("--skip-refresh is a practice-only test flag; a live weekend run always refreshes")
    else:
        ok(f"practice: nothing will be started (profile real_start={bool(prof.get('real_start'))}, bots={bot_flags}, "
           f"--dry-run={args.dry_run})")

    # 4. pause / stop / skip flags
    if C.PAUSE_FLAG.exists():
        if args.unattended:
            try:
                age_h = (time.time() - C.PAUSE_FLAG.stat().st_mtime) / 3600
                made = f"created {datetime.fromtimestamp(C.PAUSE_FLAG.stat().st_mtime):%a %m/%d %I:%M %p}, {age_h:,.1f} h ago"
            except OSError:
                made = "age unknown"
            bad(f"state\\pause.flag exists ({made}) - an unattended run must not wait forever on a stale pause "
                "(press Resume in the panel, or delete state\\pause.flag, then run again). Nothing was refreshed, exported or started.")
        else:
            warn("state\\pause.flag exists - the run will WAIT at the first checkpoint until you press Resume")
    else:
        ok("no pause.flag")
    if args.unattended:
        for f in (C.STOP_FLAG, C.SKIP_FLAG):
            if f.exists():
                warn(f"stale {f.name} from before this run started - removed")
                try:
                    f.unlink()
                except OSError:
                    pass

    # 5. disk
    try:
        gb = free_gb(Path.home() / "Downloads")
        floor = float(prof.get("min_free_gb", 3))
        if gb >= floor:
            ok(f"free disk space {gb:,.1f} GB (needs {floor:g} GB for downloads + safety copies)")
        else:
            bad(f"only {gb:,.1f} GB free on the Downloads drive (needs {floor:g} GB for downloads + safety copies)")
    except Exception as exc:  # noqa: BLE001
        warn(f"could not read free disk space: {exc}")

    # 6. workbook + Excel (process look only)
    wb = Path(ecfg.get("workbook_local_path") or "")
    if wb.is_file():
        ok(f"workbook file found: {wb.name} ({wb.stat().st_size / 1e6:,.0f} MB, saved {datetime.fromtimestamp(wb.stat().st_mtime):%m/%d %H:%M})")
    else:
        bad(f"workbook file not found: {wb}")
    # Excel must be RUNNING with Test PC2 OPEN (10/10-10/13: all six scheduled weekend refreshes failed silently because it was
    # not). Checked from the process list + the workbook's open-file evidence only - no Excel COM, nothing is touched.
    ex = excel_state()
    wname = Path(ecfg.get("workbook_name") or wb.name).name
    wstem = Path(wname).stem
    if ex.get("running") is None:
        msg = (f"could not look at Excel ({ex.get('error')}) - cannot confirm Excel is running with '{wname}' open")
        if live or args.unattended:
            bad(msg)
        else:
            warn(msg + " - the refresh bot's own pre-flight will check it")
    elif not ex["running"]:
        bad(f"Excel is NOT RUNNING - '{wname}' is not open. Open Excel and the Test PC2 workbook (let it finish loading), "
            f"then run again. Nothing was refreshed, exported or started.")
    elif not ex["all_responding"]:
        bad("Excel is NOT RESPONDING (hung) - not starting anything; close/recover Excel by hand first")
    else:
        evidence = []
        if any(wstem and wstem.lower() in t.lower() for t in ex["titles"]):
            evidence.append("window title")
        if wb.is_file():
            owners = workbook_owner_files(wb)
            if owners:
                evidence.append(f"Excel owner file {owners[0]}")
            if workbook_write_locked(wb):
                evidence.append("file is held open for editing")
        if evidence:
            ok(f"Excel is running, responding, and '{wname}' is open ({'; '.join(evidence)})")
        else:
            bad(f"Excel is running but the Test PC2 workbook '{wname}' is NOT OPEN (no window titled '{wstem}', no Excel owner "
                f"file next to it, not held open for editing; Excel windows seen: {ex['titles'][:3]}). Open Test PC2 in Excel "
                f"and let it finish loading, then run again. Nothing was refreshed, exported or started.")

    # 7. refresh bot present, nothing refreshing or running a bot right now
    rc = ecfg["refresh"]
    if (Path(rc["bot_dir"]) / "run.py").is_file():
        ok("PC2 Sheet Refresh Bot found")
    else:
        bad(f"PC2 Sheet Refresh Bot not found: {rc['bot_dir']}")
    procs = C.refresh_processes(log)
    if procs is None:
        warn("could not check whether a refresh is running - the chain checks again (and waits) before every refresh")
    elif procs:
        warn("a refresh is already running - the chain will WAIT for it")
    else:
        ok("no refresh running")
    runners = bot_runner_processes(log)
    if runners is None:
        bad("could not check whether a bot runner is already running (process check did not answer after retries) - not starting "
            "a bot that could work the same loans as one still running")
    elif runners:
        bad(f"a bot runner is already running ({runners[0][:120]}) - not starting a second one on top of it")
    else:
        ok("no bot runner already running")
    foreign = foreign_processes(os.getpid(), ecfg)
    if foreign is None:
        warn("could not check for other Command Center bots / chromedrivers (process check did not answer). If one is running, "
             "its finish-time Chrome cleanup can kill this chain's bot browsers")
    elif foreign:
        warn(f"{len(foreign)} other Command Center bot / chromedriver process(es) are running on this PC ({PW.describe(foreign)}). "
             f"When a Command Center bot finishes or stops it runs a GLOBAL Chrome cleanup that can kill this chain's bot browsers "
             f"(10/17: Clark Kent's finish killed Auth Cron's 12 Chrome sessions). Let them finish or close them before the bots start - "
             f"the chain never touches them (the watchdog will also text you if one is running while a chain bot works)")
    else:
        ok("no other Command Center bot or chromedriver running (nothing that could clean up the chain's browsers)")

    # 8. Command Center reachable + both bots verified (read-only), pinned versions
    hub = Path(ecfg["command_center"]["hub_dist"])
    if hub.is_dir():
        ok("Command Center folder reachable")
    else:
        bad(f"Command Center folder not found: {hub}")
    for step in ecfg["chain"]:
        bid = step["bot"]
        found = C.locate_bot(ecfg, log, bid, None)
        probs = list(found["problems"])
        want = (prof.get("bots") or {}).get(bid, {}).get("expected_version")
        if want and found.get("version") != want:
            probs.append(f"version is {found.get('version')} but the weekend profile is pinned to {want} "
                         f"(update profiles.weekend.bots.{bid}.expected_version after you have checked the new version)")
        if not live:
            probs = [p for p in probs if "NOT confirmed" not in p]
        if probs:
            bad(f"{found['name']}: " + "; ".join(probs))
        else:
            ok(f"{found['name']}: found, manifest {found.get('manifest_id')} v{found.get('version')}, adapter + Config.txt present")
    if live:
        missing = C.check_python_deps(ecfg, log)
        if missing:
            bad(f"python modules missing {missing}")
        else:
            ok("python modules for the bots are present")

    # 9. alert channel (live only matters)
    n = prof.get("notify") or {}
    if n.get("enabled"):
        cfg_path = hub / n.get("smtp_config_rel", "")
        keys_ok = False
        try:
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(cfg_path, encoding="utf-8")
            e = cp["email"]
            keys_ok = all(e.get(k) for k in ("smtp_host", "smtp_user", "smtp_password"))
        except Exception:  # noqa: BLE001
            keys_ok = False
        if keys_ok:
            cc = problem_cc(prof)
            ok(f"alert email channel configured (Bot_Report SMTP) -> {OWNER_EMAIL}"
               + (f"; problem emails also to {', '.join(cc)}" if cc else " only"))
        elif live and args.unattended:
            bad("alert email channel (Bot_Report SMTP in Clark Kent's config.ini) is not readable - an unattended weekend run "
                "must be able to tell Owner when it fails")
        else:
            warn("alert email channel is not readable - failures would NOT be emailed")
    else:
        warn("notify.enabled is false - nobody is emailed")

    # 9b. SMS alert channel (read-only: nothing is sent here)
    if (n.get("sms") or {}).get("enabled"):
        sms_ok, sms_line = SMS.check(ecfg, prof)
        (ok if sms_ok else warn)(sms_line)
    else:
        warn("SMS alerts are switched off (profiles.weekend.notify.sms.enabled is not true)")

    # 10. info lines
    ita_ov = (ecfg.get("ita") or {}).get("first_cutoff") or ""
    ok("ITA: the weekend profile has no chain ITA step; the refresh bot's own 'ita' step runs inside each refresh and is "
       f"gated after it. Weekday chain cutoff override is {'EMPTY (derived: last date - 1 day)' if not ita_ov else ita_ov}")
    ok("no PrivateCompany7 upload, no dialer, no Auth Inhouse step in this profile")
    pol = C.auto_resume_policy(ecfg)
    try:
        C._cutoff_dt(pol, now)
        float(pol["wait_minutes"]), int(pol["max_resumes_per_run"]), float(pol["heartbeat_minutes"])
        if pol["enabled"]:
            ok(f"auto-resume ON: a refresh that fails BEFORE pasting anything is repeated after {float(pol['wait_minutes']):g} min, at most "
               f"{int(pol['max_resumes_per_run'])} time(s) per run, not after {pol['stop_resuming_after_hhmm']}; anything else still stops")
        else:
            ok("auto-resume is OFF (profiles.weekend.auto_resume.enabled is not true) - any failure is a hard stop")
    except Exception as exc:  # noqa: BLE001
        bad(f"profiles.weekend.auto_resume is not valid ({type(exc).__name__}: {exc})")
    wp = C.privatecompany3_policy(ecfg)
    ok(f"PrivateCompany3BOB once-a-day rule: {'ON' if wp['enabled'] else 'OFF'} - if the PrivateCompany3 export fails and a saved PrivateCompany3BOB update from today exists, "
       f"PrivateCompany3 is skipped for that refresh; proactive skip of later same-day PrivateCompany3 exports is "
       f"{'ON' if wp['skip_export_when_done_today'] else 'OFF'}")

    if fails:
        raise C.ChainStop("Pre-flight failed - nothing was refreshed, exported or started: " + " | ".join(fails))
    log.ok("PRE-FLIGHT PASSED")


# ----------------------------------------------------------------------------- gates
def _step(status: "C.ChainStatus", sid: str) -> dict | None:
    return next((s for s in status.data["steps"] if s["id"] == sid), None)


def refresh_data_gate(ecfg: dict, prof: dict, log: "C.ChainLog", status: "C.ChainStatus", rid: str,
                      since: datetime, now: datetime | None = None) -> None:
    """After a refresh PASSED (chain.run_refresh already checked exit code, PASS, Save, RUN PASS): is TODAY's data really in?"""
    g = prof.get("refresh_gate") or {}
    rc = ecfg["refresh"]
    sf = Path(rc["bot_dir"]) / rc["status_file"]
    now = now or datetime.now()
    problems = []
    try:
        rs = json.loads(sf.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        rs = {}
        problems.append(f"cannot read {sf.name}: {exc}")
    try:
        if datetime.fromisoformat(str(rs.get("started"))) < since.replace(microsecond=0) - C._td(5):
            problems.append(f"{sf.name} is from an older run (started {rs.get('started')})")
    except Exception:  # noqa: BLE001
        problems.append(f"{sf.name} has no valid 'started'")
    att = (rs.get("attempt_details") or [{}])[-1]
    sheets = att.get("sheets") or {}
    # 2026-10-23 review fix #11: today's date must be the DATE part of the stamp ('<name> M-D H-MMam'), not anywhere in the name -
    # the time can look like a date (on 10/23, yesterday's 'BOB - 10-22 10-23am' matched '10-23' and passed)
    pat = re.compile(rf"(?<!\d)0?{now.month}-0?{now.day}\s+\d{{1,2}}-\d{{2}}\s*[ap]m\s*$", re.IGNORECASE)
    parts = []
    privatecompany3_skip = (_step(status, rid) or {}).get("privatecompany3_skipped")
    for name, floor in (g.get("min_rows") or {}).items():
        if name == "PrivateCompany3BOB" and privatecompany3_skip:
            parts.append(f"PrivateCompany3BOB not refreshed this run - today's update ({privatecompany3_skip.get('at', '')[11:16]}, tab '{privatecompany3_skip.get('tab')}') stands")
            continue
        sh = sheets.get(name)
        if not sh:
            problems.append(f"{name}: the refresh reported no result for this tab")
            continue
        tab = str(sh.get("tab") or "")
        rows = int(sh.get("data_rows") or 0)
        parts.append(f"{name} {rows:,} [{tab}]")
        if g.get("require_today_stamps", True) and not pat.search(tab):
            problems.append(f"{name}: tab '{tab}' is not stamped {now.month}-{now.day} (yesterday's data?)")
        if g.get("require_verified", True) and sh.get("verified") is not True:
            problems.append(f"{name}: the refresh bot did not verify the paste")
        if rows < int(floor):
            problems.append(f"{name}: only {rows:,} rows (floor {int(floor):,})")
    if g.get("require_ita_step", True):
        ita = next((s for s in att.get("steps") or [] if s.get("step") == "ita"), None)
        if not ita or ita.get("status") != "ok":
            problems.append(f"the refresh bot's 'ita' step is {ita.get('status') if ita else 'missing'}")
    st = _step(status, rid)
    if problems:
        if st:
            status.set(st, "fail", "data gate: " + "; ".join(problems)[:300])
        log.fail("Refresh DATA GATE FAILED: " + "; ".join(problems))
        raise C.ChainStop("Refresh finished but today's data is not all there (" + "; ".join(problems)[:300] + ") - "
                          "stopped before the export/bot")
    log.ok("Refresh DATA GATE passed - " + "; ".join(parts))
    if st is not None:
        st["data_gate"] = "pass"
        status.save()


def reject_breakdown(rej_csv: str | None) -> tuple[dict, int, list[str]]:
    """(reason -> count, NF count, first few ids) from a *_REJECTED.csv."""
    reasons: dict[str, int] = {}
    nf, ids = 0, []
    if not rej_csv or not Path(rej_csv).is_file():
        return reasons, nf, ids
    with Path(rej_csv).open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        first = (rd.fieldnames or [""])[0]
        for r in rd:
            why = str(r.get("Reject Reason") or "")
            for w in why.split("; "):
                key = w.split("'")[0].strip()
                reasons[key] = reasons.get(key, 0) + 1
            if why.startswith("NF") or "NF:" in why:
                nf += 1
            if len(ids) < 8:
                ids.append(str(r.get(first, "")))
    return reasons, nf, ids


def export_gate(prof: dict, step: dict, export: dict, log: "C.ChainLog", status: "C.ChainStatus") -> None:
    """Input check on the CSV the bot will read: row range, reject share (STOP), and a drift WARNING against the last good run.
    Rejected rows never reach the bot."""
    ic = (prof.get("input_checks") or {}).get(step["id"]) or {}
    rows, rej = int(export["rows"]), int(export["rejected"])
    total = rows + rej
    est = _step(status, f"{step['id']}_export")
    reasons, nf, ids = reject_breakdown((est or {}).get("rejected_csv"))
    if est is not None:
        est["nf"], est["reasons"] = nf, reasons
        status.save()
    csv_p = export.get("csv")
    last = T.load_last_good(C.STATE_DIR, C.EXPORT_DIR, step, exclude_dir=Path(str(csv_p)).parent if csv_p else None)
    problems, warnings, share = T.evaluate(ic, rows, rej, last["rows"] if last else None)
    log.info(f"Input check '{step['sheet']}': {rows:,} rows ready for the bot, {rej:,} rejected ({share:.1%}); "
             f"NF rows {nf}" + (f"; reasons {reasons}" if reasons else "")
             + (f"; last good {last['rows']:,} rows ({last['source']})" if last else "; no earlier count to compare with"))
    if rej:
        log.warn(f"{rej} rejected row(s) on '{step['sheet']}' are NOT sent to the bot (first ids {ids}) - see the *_REJECTED.csv")
    for w in warnings:
        log.warn(f"INPUT WARNING '{step['sheet']}': {w}")
    if est is not None and warnings:
        est["warning"] = "; ".join(warnings)
        status.save()
    if problems:
        if est is not None:
            status.set(est, "fail", "input check: " + "; ".join(problems)[:300])
        log.fail("INPUT CHECK FAILED: " + "; ".join(problems) + (f" - reasons {reasons}" if reasons else ""))
        raise C.ChainStop(f"Input check failed for '{step['sheet']}': " + "; ".join(problems) + " - nothing sent to the bot")
    T.save_last_good(C.STATE_DIR, step, rows, status.data.get("run_id"), datetime.now().isoformat(timespec="seconds"))
    log.ok(f"Input check passed for '{step['sheet']}'")


# ----------------------------------------------------------------------------- controls (bounded pause when unattended)
PAUSE_POLL_SECONDS = 2.0   # tests shrink this


def guarded_controls(log: "C.ChainLog", status: "C.ChainStatus", where: str, args, prof: dict) -> None:
    """chain.check_controls, except that a SCHEDULED run never waits on a Pause forever: a pause.flag that is switched on
    (or left on) for longer than profiles.weekend.safeguards.max_pause_minutes ends the run with a clear stop (and the
    failure email). A run started by hand / the panel waits as before."""
    if getattr(args, "unattended", False) and C.PAUSE_FLAG.exists() and not C.STOP_FLAG.exists():
        limit = float((prof.get("safeguards") or {}).get("max_pause_minutes", 30))
        t0 = time.monotonic()
        log.warn(f"PAUSED ({where}) during an UNATTENDED run - waiting at most {limit:g} min for Resume, then the run stops")
        while C.PAUSE_FLAG.exists() and not C.STOP_FLAG.exists():
            if time.monotonic() - t0 > limit * 60:
                raise C.ChainStop(f"state\\pause.flag stayed on for more than {limit:g} min during an unattended run ({where}) - "
                                  f"stopped instead of waiting forever. Press Resume or delete state\\pause.flag, then run again")
            time.sleep(PAUSE_POLL_SECONDS)
    C.check_controls(log, status, where)


# ----------------------------------------------------------------------------- one step
def run_step(ecfg, prof, log, status, step, i, n, prog, run_dir, args, dry, run_id, on_event=None, sms=None) -> None:
    guarded_controls(log, status, f"before weekend step {i}/{n}", args, prof)
    log.step(f"WEEKEND STEP {i}/{n}: {step['label']}")
    t0 = time.time()
    bot_name = ((ecfg.get("bots") or {}).get(step.get("bot")) or {}).get("name") or step.get("label") or step.get("id")
    if step.get("refresh_before", True):
        since = datetime.now()
        rid = f"{step['id']}_refresh"
        C.run_refresh_resilient(ecfg, log, status, rid, f"Refresh Test PC2 before {step['label']}", args.skip_refresh,
                                controls=lambda where: guarded_controls(log, status, where, args, prof),
                                bot_started=prog.done(step["id"], "bot_started"), on_event=on_event)
        if not args.skip_refresh:
            refresh_data_gate(ecfg, prof, log, status, rid, since)
            if sms:
                sms.send("refresh_done", SMS.msg_refresh_done(i, n, bot_name), key=f"refresh_done:{step['id']}")
    guarded_controls(log, status, f"weekend step {i}/{n} before export", args, prof)
    export = C.export_sheet(ecfg, log, status, step, run_dir)
    export_gate(prof, step, export, log, status)
    guarded_controls(log, status, f"weekend step {i}/{n} before bot start", args, prof)
    if prog.done(step["id"], "bot_started"):
        if args.override_lock and C.is_owner():
            log.warn(f"{step['label']}: started earlier today and did not finish - starting it AGAIN because Owner passed "
                     f"--override-lock (check its earlier results first)")
        else:
            raise C.ChainStop(
                f"{step['label']} was already STARTED earlier today (run {prog.data[step['id']]['bot_started']['run_id']}) and "
                f"did not finish cleanly. The weekend chain never restarts a bot by itself. Look at that run's results, then "
                f"either leave it or run again with --override-lock (Owner only).")
    prog.mark(step["id"], "bot_started", run_id)
    if sms:
        sms.send("bot_started", SMS.msg_bot_started(bot_name, export.get("rows")), key=f"bot_started:{step['id']}")
    t_bot = time.time()
    C.run_bot(ecfg, log, status, step, export, run_dir, dry_flag=dry)    # raises ChainIncomplete when a stop-bot did not attempt its rows
    inc = next((x for x in (status.data.get("incomplete") or []) if x.get("step_id") == step["id"]), None)
    if not inc:   # an INCOMPLETE bot is NOT marked done: a hand re-run refuses it (started, not finished) until Owner has checked and uses --override-lock
        prog.mark(step["id"], "bot_done", run_id)
    if sms:
        counters = ((_step(status, f"{step['id']}_wait") or {}).get("result") or {}).get("counters")
        if inc:
            sms.send("bot_finished", SMS.msg_bot_incomplete(bot_name, inc, C._hms(time.time() - t_bot)), key=f"bot_finished:{step['id']}")
        else:
            sms.send("bot_finished", SMS.msg_bot_finished(bot_name, export.get("rows"), C._hms(time.time() - t_bot), counters),
                     key=f"bot_finished:{step['id']}")
    if inc:
        log.warn(f"WEEKEND STEP {i}/{n} done in {C._hms(time.time() - t0)} but INCOMPLETE: {step['label']} - {inc.get('text')}")
    else:
        log.ok(f"WEEKEND STEP {i}/{n} done in {C._hms(time.time() - t0)}: {step['label']}")


# ----------------------------------------------------------------------------- report + email
def _secs(st: dict) -> str:
    try:
        return C._hms((datetime.fromisoformat(st["finished"]) - datetime.fromisoformat(st["started"])).total_seconds())
    except Exception:  # noqa: BLE001
        return "-"


def failed_step_label(data: dict) -> str:
    for s in data.get("steps") or []:
        if s.get("status") == "fail":
            return s.get("label") or s.get("id")
    cur = data.get("current_step")
    for s in data.get("steps") or []:
        if s["id"] == cur:
            return s.get("label") or cur
    return "before the first step (pre-flight / locks)"


def incomplete_short(data: dict) -> str:
    """'Auth Cron: 359 of 1,398 rows never attempted' (for the email subject / SMS)."""
    return "; ".join(f"{i.get('bot_name') or i.get('bot_id')}: {int(i.get('never') or 0):,} of {int(i.get('total') or 0):,} rows never attempted"
                     for i in data.get("incomplete") or [])


def incomplete_body(data: dict, report: str) -> str:
    inc = data.get("incomplete") or []
    stop = any(i.get("stop") for i in inc)
    what = ("The chain STOPPED right after it (nothing after it was started)." if stop else
            "It was the last step, so the chain only alerts; nothing else was affected.")
    lines = [f"INCOMPLETE - the weekend PC2 chain ended, but NOT every row was attempted. It is NOT a pass.", "",
             f"INCOMPLETE: {incomplete_short(data)}"]
    for i in inc:
        lines += ["", f"{i.get('bot_name') or i.get('bot_id')}: {i.get('text')}"]
    lines += ["", "What it means: the bot itself reported success, but loans in its list were never worked this run (they were not paid or declined by "
                  "this run - they were simply skipped). The usual cause is the bot's browsers being closed by something else on the PC "
                  "(for example another Command Center bot finishing and cleaning up all Chrome windows).",
              f"What the chain did: {what} Nothing was killed or restarted.",
              "What to do: open the COMPLETE csv named in the report, work out which loans are missing from it, and re-run just those by hand "
              "(the bots skip loans already attempted today). Do not start Command Center bots while a chain bot is running.",
              f"Time: {datetime.now():%m/%d/%Y %I:%M %p} CT   Machine: {os.environ.get('COMPUTERNAME', '')}", "",
              "----- run report -----", report]
    return "\n".join(lines) + "\n"


def build_report(data: dict, prof: dict, live: bool) -> str:
    by = {s["id"]: s for s in data.get("steps") or []}
    res = str(data.get("result"))
    day = datetime.fromisoformat(data["started"]) if data.get("started") else datetime.now()
    out = [f"PC2 CRON CHAIN - WEEKEND - {day:%a %m/%d/%Y} - {res}",
           f"Mode: {'LIVE' if live else 'PRACTICE (nothing was started)'}   Run {data.get('run_id')}   "
           f"{str(data.get('started'))[11:19]} -> {str(data.get('finished') or '')[11:19] or 'still running'}",
           f"Host: {os.environ.get('COMPUTERNAME', '')}   Log: {data.get('log')}"]
    if data.get("error"):
        out.append(f"Reason: {data['error']}")
    for i in data.get("incomplete") or []:
        out.append(f"INCOMPLETE ({i.get('bot_name') or i.get('bot_id')}): {int(i.get('never') or 0):,} of {int(i.get('total') or 0):,} rows never attempted "
                   f"({i.get('pct')}%) - {'; '.join(i.get('reasons') or [])}")
    ar = data.get("auto_resume") or {}
    if ar.get("events"):
        out += ["", f"AUTOMATIC RESUME / PRIVATECOMPANY3 RULE (resumes used {ar.get('used', 0)} of {ar.get('max', '?')})"]
        out += [f"  {str(e.get('at'))[11:16]}  {e.get('text')}" for e in ar["events"]]
    for n, step in enumerate(prof.get("chain") or [], start=1):
        sid = step["id"]
        out += ["", f"STEP {n}: {step['label']}"]
        r, e, w, s = by.get(f"{sid}_refresh"), by.get(f"{sid}_export"), by.get(f"{sid}_wait"), by.get(f"{sid}_start")
        if r:
            out.append(f"  Refresh : {r['status']}  {_secs(r)}  {r.get('detail', '')}")
            tabs = (r.get("sheets") or {})
            if tabs:
                out.append("            rows " + ", ".join(f"{k} {v:,}" for k, v in tabs.items()))
            if r.get("privatecompany3_skipped"):
                ws = r["privatecompany3_skipped"]
                out.append(f"            PrivateCompany3BOB NOT refreshed in this run: already updated today at {str(ws.get('at'))[11:16]} "
                           f"(tab '{ws.get('tab')}'), one update a day is enough")
        else:
            out.append("  Refresh : not reached")
        if e:
            out.append(f"  Export  : {e['status']}  {e.get('rows', 0):,} rows ready, {e.get('rejected', 0):,} rejected, "
                       f"{e.get('nf', 0)} NF   [{e.get('sheet_actual') or step.get('sheet')}]")
            if e.get("reasons"):
                out.append(f"            reasons: {e['reasons']}")
            if e.get("warning"):
                out.append(f"            WARNING: {e['warning']}")
            if e.get("csv"):
                out.append(f"            file: {e['csv']}")
            if e.get("rejected_csv"):
                out.append(f"            rejected: {e['rejected_csv']}")
        else:
            out.append("  Export  : not reached")
        if w:
            counters = (w.get("result") or {}).get("counters") if isinstance(w.get("result"), dict) else None
            out.append(f"  Bot     : {w['status']}  {_secs(w)}  {w.get('detail', '')}")
            if counters:
                out.append(f"            counts: {json.dumps(counters)}")
        elif s:
            out.append(f"  Bot     : {s['status']}  {s.get('detail', '')}")
        else:
            out.append("  Bot     : not reached")
    saved = [s for s in data.get("steps") or [] if s["id"].endswith("_refresh") and s.get("saved_at")]
    if saved:
        out += ["", f"Workbook: saved by the last refresh at {str(saved[-1]['saved_at'])[11:19]} "
                    f"(safety copy {Path(str(saved[-1].get('safety_copy'))).name}); left open."]
    out += ["", f"Nothing was uploaded to PrivateCompany7; no dialer ran; no Auth Inhouse step is part of this profile."]
    return "\n".join(out)


class RichBody(str):
    """2026-11-24 Owner: snapshot-style emails. A plain-text body (it IS the str, so every caller, log line and test that
    treats the body as text is unchanged) that also carries the HTML version and files to attach. smtp_send uses them."""
    html: str | None = None
    attachments: tuple = ()


def rich(text: str, html: str | None, attachments=()) -> str:
    b = RichBody(text)
    b.html = html
    b.attachments = tuple(Path(a) for a in attachments or () if a and Path(a).is_file())
    return b


_ASCII_SUBJ = {"\u2713": "OK", "\u26a0": "WARNING", "\u2717": "x", "\u2014": "-", "\u2013": "-", "\u00b7": "|",
               "\u00f7": "/", "\u2192": "->", "\u2022": "-", "\u2026": "..."}


def _ascii_subject(s: str) -> str:
    """2026-12-02 Owner: subjects are pure ASCII (same map as snapshot_email); anything else unknown is folded/dropped."""
    import unicodedata
    s = str(s)
    for k, v in _ASCII_SUBJ.items():
        s = s.replace(k, v)
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")


def _mime_for(subject: str, body: str):
    """multipart (text + HTML [+ files]) when we can; plain text only if building the HTML fails for any reason."""
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart
    html = getattr(body, "html", None)
    if not html:
        try:   # any other alert (weekend chain, watchdog, DID NOT START...) gets the same header/colour around its own words
            import snapshot_email as SE
            html = SE.generic(subject, str(body))[1]
        except Exception:  # noqa: BLE001
            html = None
    if not html:
        return MIMEText(str(body), "plain", "utf-8")
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(str(body), "plain", "utf-8"))
    html = html.encode("ascii", "xmlcharrefreplace").decode("ascii")   # 2026-12-02: HTML part is always pure ASCII (base64 below)
    alt.attach(MIMEText(html, "html", "utf-8"))
    files = [p for p in getattr(body, "attachments", ()) or () if Path(p).is_file()]
    if not files:
        return alt
    msg = MIMEMultipart("mixed")
    msg.attach(alt)
    for p in files:
        part = MIMEApplication(Path(p).read_bytes(), Name=Path(p).name)
        part["Content-Disposition"] = f'attachment; filename="{Path(p).name}"'
        msg.attach(part)
    return msg


def smtp_send(ecfg: dict, prof: dict, to: list[str], subject: str, body: str) -> None:
    n = prof.get("notify") or {}
    path = Path(ecfg["command_center"]["hub_dist"]) / n["smtp_config_rel"]
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    e = cp["email"]
    try:
        msg = _mime_for(subject, body)
    except Exception:  # noqa: BLE001 - never lose an alert over formatting
        msg = MIMEText(str(body), "plain", "utf-8")
    msg["Subject"] = _ascii_subject(_PCL.tagged(subject) if _PCL else subject)
    msg["From"] = e.get("from_email", "bot-report@example.com")
    msg["To"] = ", ".join(to)
    with smtplib.SMTP(e.get("smtp_host"), int(e.get("smtp_port", "587")), timeout=120) as s:
        if e.get("use_tls", "true").lower() in ("1", "true", "yes", "on"):
            s.starttls()
        s.login(e.get("smtp_user"), e.get("smtp_password"))
        s.sendmail(msg["From"], to, msg.as_string())


def problem_cc(prof: dict) -> list[str]:
    """2026-11-11 Owner: Manager is copied on PROBLEM emails only (FAILED / INCOMPLETE / DID NOT START / end-step alerts /
    watchdog). Config notify.problem_cc, but only addresses in PROBLEM_CC_ALLOWED (code) are ever used."""
    n = prof.get("notify") or {}
    return [a.strip().lower() for a in (n.get("problem_cc") or [])
            if a.strip().lower() in PROBLEM_CC_ALLOWED and a.strip().lower() != OWNER_EMAIL]


def alert_recipients(prof: dict, problem: bool) -> list[str]:
    """Who an alert goes to: always Owner; plus problem_cc on problem emails."""
    out = [OWNER_EMAIL]
    if problem:
        out += [a for a in problem_cc(prof) if a not in out]
    return out


def notify(ecfg: dict, prof: dict, log: "C.ChainLog", live: bool, subject: str, body: str, *, problem: bool = False) -> bool:
    """One email to Owner (plus problem_cc - Manager - when problem=True). Practice runs never send. Never raises.
    Any other recipient in config is dropped."""
    n = prof.get("notify") or {}
    if not n.get("enabled"):
        log.info("Email alerts are disabled in config (profiles.weekend.notify.enabled=false)")
        return False
    wanted = [a.strip() for a in (n.get("to") or []) if a.strip()]
    others = [a for a in wanted if a.lower() != OWNER_EMAIL]
    if others:
        log.warn(f"Ignored non-Owner alert recipient(s) {others} - notify.to may only hold {OWNER_EMAIL} "
                 f"(problem emails also go to notify.problem_cc)")
    dropped_cc = [a for a in (n.get("problem_cc") or []) if a.strip() and a.strip().lower() not in PROBLEM_CC_ALLOWED]
    if dropped_cc:
        log.warn(f"Ignored notify.problem_cc address(es) {dropped_cc} - only {sorted(PROBLEM_CC_ALLOWED)} are allowed")
    if OWNER_EMAIL not in [a.lower() for a in wanted]:
        log.warn("No alert email sent: Owner is not in profiles.weekend.notify.to")
        return False
    to = alert_recipients(prof, problem)
    if not live:
        log.dry(f"WOULD EMAIL {', '.join(to)}: {subject}")
        return False
    try:
        smtp_send(ecfg, prof, to, subject, body)
        log.ok(f"Email sent from Bot_Report to {', '.join(to)}: {subject}")
        return True
    except Exception as exc:  # noqa: BLE001
        log.warn(f"EMAIL FAILED ({type(exc).__name__}: {str(exc)[:200]}) - the log and panel still have the result")
        return False


def failure_body(data: dict, report: str, resume_note: str) -> str:
    used = int((data.get("auto_resume") or {}).get("used") or 0)
    retried = ("Nothing was retried." if not used else
               f"It had automatically resumed a refresh {used} time(s) first (listed in the report below); nothing else was retried and no bot was restarted.")
    return (f"The weekend PC2 chain stopped. {retried}\n\n"
            f"Failed at: {failed_step_label(data)}\nReason: {data.get('error') or data.get('result')}\n"
            f"Time: {datetime.now():%m/%d/%Y %I:%M %p} CT   Machine: {os.environ.get('COMPUTERNAME', '')}\n\n"
            f"{resume_note}\n\n----- run report -----\n{report}\n")


RESUME_NOTE = ("State is kept: the log, exports and progress files are untouched. Finished steps are skipped on the next run. "
               "A bot that was started but did not finish is NOT restarted automatically - check its results first. "
               "To resume: fix the cause, then run 'run_weekend.bat' (or the panel's Weekend Chain button) again. "
               "A bot that was left running (timeout) is still running - leave it or stop it yourself.")


# ----------------------------------------------------------------------------- exit paths (WHAT_HAPPENED on every one)
def install_signal_handlers() -> None:
    """Console closed / taskkill without /f / SIGTERM become a KeyboardInterrupt, so the run's finally-block still cleans up and
    writes WHAT_HAPPENED.txt. (A hard kill or power loss cannot be caught - weekend_watchdog.py covers that.)"""
    def _h(signum, frame):  # noqa: ARG001
        raise KeyboardInterrupt(f"the process was asked to end (signal {signum})")
    for name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _h)
            except (ValueError, OSError):
                pass


def write_exit_file(ctx: dict, outcome: str, err: str, email_note: str, extra: list[str] | None = None) -> str | None:
    """Write WHAT_HAPPENED.txt (latest + run folder). Never raises."""
    try:
        text = S.build_what_happened(ctx["status"].data, ctx["prof"], outcome=outcome, err=err, live=ctx["live"],
                                     unattended=ctx["unattended"], written_by="weekend.py", email_note=email_note,
                                     run_dir=ctx["run_dir"], extra=extra)
        S.write_what_happened(text, ctx["live"], ctx["run_dir"], owner=ctx["owner"])
        return text
    except Exception:  # noqa: BLE001
        return None


def _atexit_guard(ctx: dict) -> None:
    """Last resort: the interpreter is exiting and the normal exit path never finished (an error inside the finally-block, an
    unexpected SystemExit...). Release our lock, close the panel status, record the daily lock and still write the file."""
    if ctx.get("final"):
        return
    why = "the program exited before it could write its own final summary"
    for fn in (lambda: ctx["status"].finish("FAIL", why),
               lambda: C.update_daily_lock(ctx.get("lock_path"), ctx["status"].data.get("run_id"), "FAIL"),
               C.release_running_lock):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass
    write_exit_file(ctx, "ENDED UNEXPECTEDLY", why, "unknown - the fallback path does not send email")
    ctx["final"] = True


def _email_note(live: bool, kind: str, result: str, prof: dict, notified: bool | None) -> str:
    if not live:
        return "none - practice runs never email (the log has a WOULD EMAIL line)."
    if kind == "STOPPED":
        return "none - stopping from the panel never sends an email."
    if result.startswith("PASS") and not (prof.get("notify") or {}).get("send_summary", True):
        return "none - the PASS summary email is switched off in config."
    if notified:
        to = alert_recipients(prof, problem=not result.startswith("PASS"))
        return f"sent to {', '.join(to)} from Bot_Report at {datetime.now():%I:%M %p} CT (same words as below)."
    return ("NOT sent - the email failed or alerts are disabled (see the 'EMAIL FAILED' / 'No alert email' line in the log). "
            "This file and the log are the only record.")


# ----------------------------------------------------------------------------- main
def run(args, cfg: dict) -> int:
    t_run_start = time.time()
    prof = weekend_profile(cfg)
    ecfg = effective_cfg(cfg, prof)
    live = is_live(prof, args)
    dry = not live
    lock_kind = "weekend" if live else "weekend_dry"
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = C.LOG_DIR / f"weekend_{run_id}.log"
    log = C.ChainLog(log_path)
    flags = {"dry_run": dry, "profile": "weekend", "unattended": bool(args.unattended), "skip_refresh": bool(args.skip_refresh),
             "override_lock": bool(args.override_lock), "user": os.environ.get("USERNAME"), "host": os.environ.get("COMPUTERNAME")}
    log.info("=" * 78)
    log.info(f"PC2 CRON CHAIN - WEEKEND PROFILE   run {run_id}")
    log.info(f"Bot starts: {'LIVE (profile + both bot switches are ON)' if live else 'PRACTICE - nothing will be started, only logged'}")
    log.info("Steps: refresh -> PrivateCompany2 Collection Cron ('privatecompany2 Cron') -> refresh -> Auth Cron Bot ('Auth Cron').  "
             "No Auth Inhouse, no ITA step, no dialer, no PrivateCompany7.")
    log.info(f"By {flags['user']} on {flags['host']}   log: {log_path}")
    log.info("=" * 78)
    sms = SMS.SmsNotifier(ecfg, prof, log, live)    # texts: live runs only (practice logs WOULD TEXT); never raises, never stops the chain
    status = C.ChainStatus(run_id, "weekend", dry, log_path, flags)
    status.data["profile"] = "weekend"
    status.data["profile_label"] = prof.get("label", "Weekend chain")
    run_dir = C.EXPORT_DIR / f"{run_id}_weekend"
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = None
    result, err, kind = "FAIL", "", "FAILED"
    t_start = time.time()
    # ctx lets the exit paths (finally, atexit) write WHAT_HAPPENED.txt. 'owner' = this run holds the running lock AND the daily
    # lock, i.e. it is allowed to speak for "the" run; a refused run only writes a copy inside its own run folder.
    ctx = {"status": status, "prof": prof, "live": live, "unattended": bool(args.unattended), "run_dir": run_dir,
           "owner": False, "lock_taken": False, "final": False, "lock_path": None}
    atexit.register(_atexit_guard, ctx)
    try:
        try:
            prior, prior_alive = S.peek_running_file()
            C.take_running_lock(log, run_id)
            ctx["lock_taken"] = True
            if prior and not prior_alive:
                log.warn(f"cleanup: the previous run {prior.get('run_id', '?')} (pid {prior.get('pid', '?')}) ended without finishing "
                         f"(crash, kill or reboot). Its stale chain.running was replaced; its leftovers are tidied below. "
                         f"Nothing it had finished is lost - finished steps are skipped.")
            S.remove_stale_control_flags(log, t_run_start)
            sg = prof.get("safeguards") or {}
            if getattr(args, "reset_test_lock", False) and live:
                log.warn("--reset-test-lock ignored: it is for practice only - live locks are never reset automatically")
            elif not live and (getattr(args, "reset_test_lock", False) or sg.get("auto_reset_test_locks")):
                S.reset_test_locks(log, lock_kind)
            lock_path = C.check_daily_lock(log, lock_kind, bool(args.override_lock), run_id)
            ctx["lock_path"], ctx["owner"] = lock_path, True
            status.publish = True
            status.save()
            steps = list(ecfg["chain"])
            n = len(steps)
            status.set_plan(plan_for(ecfg, steps))
            write_exit_file(ctx, "IN PROGRESS", "", "none yet")
            preflight(ecfg, prof, args, live, log, status)
            prog = C.DayProgress(lock_kind)
            sms.send("started", SMS.msg_started(f"{datetime.now():%a %m/%d %I:%M%p}".replace(" 0", " ")))
            for i, step in enumerate(steps, start=1):
                if prog.done(step["id"], "bot_done"):
                    log.ok(f"WEEKEND STEP {i}/{n} SKIPPED - already finished earlier today: {step['label']} "
                           f"(run {prog.data[step['id']]['bot_done']['run_id']}). A finished cron is never run twice.")
                    status.set(status.add(f"{step['id']}_wait", f"{step['label']} - already finished today"),
                               "skipped", "already finished earlier today (resume)")
                    continue
                try:
                    run_step(ecfg, prof, log, status, step, i, n, prog, run_dir, args, dry, run_id,
                             on_event=lambda: (write_exit_file(ctx, "IN PROGRESS", "", "none yet"), sms.retry_events(status)),
                             sms=sms)
                except C.ChainSkip as sk:
                    log.warn(f"WEEKEND STEP {i}/{n} SKIPPED from the panel ({sk}): {step['label']}")
                    have = {s["id"] for s in status.data["steps"]}
                    for p in status.data.get("plan") or []:
                        if p["id"].startswith(step["id"] + "_") and p["id"] not in have:
                            status.set(status.add(p["id"], p["label"]), "skipped", "skipped from the panel")
            result, kind = ("PASS (DRY RUN)" if dry else "PASS"), "PASSED"
            if status.data.get("incomplete") and not dry:    # a bot finished (ok) but did not attempt all its rows: never a PASS
                result, kind, err = "INCOMPLETE", "INCOMPLETE", C.incomplete_summary(status.data)
                log.fail(f"WEEKEND CHAIN INCOMPLETE: {err}")
        except C.ChainIncomplete as exc:
            err, result, kind = str(exc), "INCOMPLETE", "INCOMPLETE"
            log.fail(f"WEEKEND CHAIN INCOMPLETE: {err}")
        except C.ChainStop as exc:
            err = str(exc)
            if status.data.get("stopped_by_user"):
                result, kind = "STOPPED", "STOPPED"
            log.fail(f"WEEKEND CHAIN STOPPED: {err}")
        except (KeyboardInterrupt, SystemExit) as exc:
            err = "interrupted - " + (str(exc) or "Ctrl+C, the window was closed, or the process was asked to end")
            kind = "INTERRUPTED"
            log.fail(f"WEEKEND CHAIN INTERRUPTED: {err}")
        except Exception as exc:  # noqa: BLE001
            import traceback
            err = f"{type(exc).__name__}: {exc}"
            kind = "CRASHED"
            log.fail(f"WEEKEND CHAIN CRASHED: {err}")
            for ln in traceback.format_exc().splitlines():
                log.fail("   " + ln)
        finally:
            for fn in (lambda: status.finish(result, err),
                       lambda: C.update_daily_lock(lock_path, run_id, result),
                       C.release_running_lock):
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    log.warn(f"cleanup step failed: {type(exc).__name__}: {exc}")
            if ctx["lock_taken"]:   # only the owner of chain.running may clear the panel flags (never another live run's Stop/Skip)
                for f in (C.SKIP_FLAG, C.STOP_FLAG):
                    try:
                        f.unlink()
                    except OSError:
                        pass
            outcome = ("PASSED" if live else "PASSED (PRACTICE)") if kind == "PASSED" else kind
            write_exit_file(ctx, outcome, err, "being sent now - see the log" if live and kind not in ("STOPPED", "PASSED") else "see below")
        # ---- 2026-10-28 results history (Owner: collections / amounts vs declines per day for the panel's Results tab).
        # Its own try: any failure only logs a warning - it never changes the run's result, the report or the email.
        try:
            import results_history as RH
            n_rh = RH.append_run(status.data, C.STATE_DIR)
            if n_rh:
                log.info(f"results history: {n_rh} row(s) -> state\\results_history.csv")
        except Exception as exc:  # noqa: BLE001
            try:
                log.warn(f"results history not written (the run's result is unchanged): {type(exc).__name__}: {exc}")
            except Exception:  # noqa: BLE001
                pass
        # ---- final report + email (never raises)
        notified = None
        try:
            report = build_report(status.data, prof, live)
            (run_dir / "WEEKEND_REPORT.txt").write_text(report + "\n", encoding="utf-8")
            (C.STATE_DIR / f"weekend_report_{run_id}.json").write_text(
                json.dumps({"result": result, "error": err, "report": report, "status": status.data}, indent=2, default=str),
                encoding="utf-8")
            log.info("")
            for ln in report.splitlines():
                log.info(ln)
            day = f"{datetime.now():%a %m/%d}"
            if result.startswith("PASS"):
                if (prof.get("notify") or {}).get("send_summary", True):
                    nres = int((status.data.get("auto_resume") or {}).get("used") or 0)
                    notified = notify(ecfg, prof, log, live, f"PC2 weekend chain finished OK - {day}"
                                      + (f" (after {nres} automatic resume{'s' if nres != 1 else ''})" if nres else "")
                                      + ("" if live else " (PRACTICE)"), report + "\n")
            elif result != "STOPPED":
                what = S.build_what_happened(status.data, prof, outcome=outcome, err=err, live=live, unattended=bool(args.unattended),
                                             written_by="weekend.py (emailed copy)", email_note="this email", run_dir=run_dir)
                if kind == "INCOMPLETE":
                    notified = notify(ecfg, prof, log, live, f"PC2 WEEKEND CHAIN INCOMPLETE - {day} - {incomplete_short(status.data) or err[:90]}",
                                      incomplete_body(status.data, report) + "\n\n----- WHAT HAPPENED -----\n" + what, problem=True)
                else:
                    notified = notify(ecfg, prof, log, live, f"PC2 WEEKEND CHAIN FAILED - {day} - {failed_step_label(status.data)}",
                                      failure_body(status.data, report, RESUME_NOTE) + "\n\n----- WHAT HAPPENED -----\n" + what, problem=True)
        except Exception as exc:  # noqa: BLE001
            log.warn(f"final report/email step failed: {type(exc).__name__}: {exc}")
        try:   # SMS (never raises; the summary / stop text is independent of the report and the email above)
            if result.startswith("PASS"):
                rows = [((ecfg["bots"].get(s["bot"]) or {}).get("name") or s["label"], (_step(status, f"{s['id']}_export") or {}).get("rows"))
                        for s in ecfg["chain"]]
                sms.send("finished", SMS.msg_finished(C._hms(time.time() - t_start), rows, int((status.data.get("auto_resume") or {}).get("used") or 0)))
            elif kind == "INCOMPLETE":
                inc = status.data.get("incomplete") or []
                why = "; ".join(f"{int(i.get('never') or 0):,} of {int(i.get('total') or 0):,} rows never attempted ({i.get('bot_name') or i.get('bot_id')})"
                                for i in inc) or err
                if any(i.get("stop") for i in inc):
                    why += ". Chain stopped; nothing after it ran."
                sms.send("stopped", SMS.msg_stopped(kind, failed_step_label(status.data), why))
            else:
                sms.send("stopped", SMS.msg_stopped(kind, failed_step_label(status.data), err or result))
        except Exception:  # noqa: BLE001
            log.warn(SMS.FAIL_LINE)
        write_exit_file(ctx, outcome, err, _email_note(live, kind, result, prof, notified))
        ctx["final"] = True
        return C._report(log, status, result, err, t_start)
    finally:
        try:
            atexit.unregister(_atexit_guard)
        except Exception:  # noqa: BLE001
            pass
        if not ctx["final"]:
            _atexit_guard(ctx)   # normal path never reached its end (an exception escaped): still write the file now

def show_plan(cfg: dict) -> int:
    prof = weekend_profile(cfg)
    ecfg = effective_cfg(cfg, prof)
    print("WEEKEND PROFILE (read-only plan, nothing started)")
    print(f"  profile real_start = {bool(prof.get('real_start'))}   bots: "
          + ", ".join(f"{k}={bool(v.get('real_start'))}" for k, v in (prof.get('bots') or {}).items()))
    for n, step in enumerate(ecfg["chain"], 1):
        b = ecfg["bots"][step["bot"]]
        print(f"  {n}. refresh -> export '{step['sheet']}' -> {b['name']} (v{(prof['bots'][step['bot']] or {}).get('expected_version')}, "
              f"timeout {b.get('finish_timeout_minutes')} min)")
    pol = C.auto_resume_policy(ecfg)
    wp = C.privatecompany3_policy(ecfg)
    print(f"  auto-resume: {'ON' if pol['enabled'] else 'OFF'} - a refresh that fails before pasting anything waits {float(pol['wait_minutes']):g} min "
          f"and runs again, max {int(pol['max_resumes_per_run'])} per run, not after {pol['stop_resuming_after_hhmm']}; "
          f"a bot is never re-run; anything else stops")
    print(f"  PrivateCompany3BOB once a day: {'ON' if wp['enabled'] else 'OFF'} - PrivateCompany3 export failure + a saved PrivateCompany3BOB update from today = skip PrivateCompany3 "
          f"(other sheets still refresh); skip PrivateCompany3 proactively on later same-day refreshes: {'ON' if wp['skip_export_when_done_today'] else 'OFF'}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PC2 Cron Chain WEEKEND profile (practice unless profiles.weekend switches are on)")
    ap.add_argument("--dry-run", action="store_true", help="Force PRACTICE even if the weekend switches are on")
    ap.add_argument("--skip-refresh", action="store_true", help="PRACTICE test only: do not refresh")
    ap.add_argument("--unattended", action="store_true", help="Scheduler mode: latest-start cutoff, a stale pause.flag stops the run")
    ap.add_argument("--any-day", action="store_true", help="Owner only: allow a LIVE run on a weekday")
    ap.add_argument("--override-lock", action="store_true", help="Owner only: run again today / restart a half-run bot")
    ap.add_argument("--reset-test-lock", action="store_true",
                    help="PRACTICE only: rename today's practice lock + progress files so a rehearsal can be repeated (live locks are never reset)")
    ap.add_argument("--show-plan", action="store_true", help="Print the plan and switch states, start nothing")
    args = ap.parse_args(argv)
    for d in (C.LOG_DIR, C.STATE_DIR, C.EXPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    install_signal_handlers()
    cfg = C.load_config()
    if args.show_plan:
        return show_plan(cfg)
    retired = ((cfg.get("profiles") or {}).get("weekend") or {}).get("retired")
    if retired:
        # 2026-10-23 review fix #6 (Owner: "the weekend run was just a test, it can be removed"): the daily chain runs 7 days and
        # keeps its own lock; a second, separately-locked run could work the same loans twice. Nothing is refreshed or started.
        print(f"The weekend run is RETIRED: {retired}\nNothing was refreshed or started. Use run_chain.bat (the daily chain).")
        return 2
    return run(args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())