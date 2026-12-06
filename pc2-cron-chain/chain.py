#!/usr/bin/env python3
"""
PC2 Cron Chain - daily collection chain orchestrator for Owner (HUB-PC).

  5:05 AM EVERY day Mon-Sun (2026-10-22, Owner: one live daily run, the separate weekend run is retired; task 'PC2 Cron Chain',
           weekly trigger, local time). A scheduled run first WAITS while Clark Kent / the Notes Scraper are still running
           (wait_for_sdir below; main_chain.wait_for_sdir_max_min, then it starts anyway with an alert). Since 2026-10-22 it no
           longer waits for S.D.I.R: S.D.I.R keeps 8:00 AM and waits for the chain instead, so the two can never deadlock.
  (until 2026-10-22: 7:30 AM; task 'PC2 Cron Chain', run_chain.bat --unattended; 2026-10-19: the MAIN chain = run_main(), everything the live weekend
           runner proved - refresh gate, input checks, per-cron switches, status/WHAT_HAPPENED/CHAIN_REPORT, email + SMS, auto-resume,
           daily lock, never re-run a finished cron / never restart a started one. Auth Inhouse has its own switch
           main_chain.steps.auth_inhouse_cron.real_start, shipped FALSE. `python chain.py --show-plan` prints it, read-only.)
           refresh Test PC2 -> PrivateCompany2 Collection Cron ('privatecompany2 Cron')      -> wait until finished
           refresh Test PC2 -> Inception Trans Auth update (ita_update.py, once a day)
                           -> Auth Cron Bot ('Auth Inhouse Cron')         -> wait until finished
           refresh Test PC2 -> Auth Cron Bot ('Auth Cron')                -> wait until finished
  ad hoc   refresh Test PC2 -> Delinquent Dialer step   (python chain.py --dialer)
  on demand (panel buttons, 2026-10-15): python chain.py --dialer-id delinquent_LIST_ID_A|zero_pay [--refresh]
           (zero_pay = 0 Pay Dialer, dialer list LIST_ID_B, same flow as LIST_ID_A)
           optional refresh -> export + row checks -> your OK -> PrivateCompany7 upload STUB (logs WOULD UPLOAD, uploads nothing)
  2026-11-10 Owner: "do not dedupe I want raw numbers sent, Ops Agent will dedupe on her end" - phone dedupe is OFF
(dialer_phone_dedupe.PHONE_DEDUPE_ENABLED = False): dialer exports keep every row; repeats are only counted.
(was) 2026-10-20: every dialer export is phone-deduped (first row in sheet order wins; repeats -> *_REJECTED.csv 'duplicate phone'
           + exports\\<run>\\_dialer_dedupe\\) and the upload step re-reads the file and refuses if any number repeats.

DRY RUN BY DEFAULT. Bots are started ONLY when config.json "real_start" is true AND the bot's own
"real_start" is true (and the bot is "confirmed"). Otherwise the chain logs exactly what it WOULD start
(folder, adapter, job inputs, CSV) and simulates "finished".

A failed refresh, export, or bot run = HARD STOP (nothing after it runs).
Stdlib only. Never touches Command Center files (reads them as text only), never saves Test PC2 - EXCEPT the Mail-In end step, which saves it once through final_save_once.ps1.
2026-10-23 (Owner, after the H: drive hang that stopped the 5:05 AM run): every PowerShell / tasklist / python check goes through
procsafe.run (always a timeout, never a window, and a timed-out child is ended with its own process tree only); the pre-flight Excel
check looks up to 4 times (Python-native first, then tasklist, then PowerShell) before it fails; and the pre-flight logs the
4:45 AM health check result (morning_health_check.py). Started bots (refresh, crons, ITA) are still never killed by the chain.
"""
from __future__ import annotations

import argparse
import csv
import getpass
import glob
import json
import ntpath
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import chain_owner as CO           # 2026-12-02: one owner per day across both PCs + the 5:20 standby (C:\PC2 Workbook\_control)
import dialer_phone_dedupe as PD   # 2026-10-20: never the same phone number twice in a dialer file
import procsafe as PS              # 2026-10-23: bounded, windowless child processes (no pile-up of stuck powershell/conhost)
import procwatch as PW
import shared_sends as SS          # 2026-12-02: one 'sent today' record for both PCs' dialer emails (C:\PC2 Workbook\_control)
import thresholds as T

try:                               # 2026-12-02: close Test PC2 at the end on a PC that does not hold the file (pywin32)
    import pythoncom
    import win32com.client
except Exception:  # noqa: BLE001
    pythoncom = None

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
LOG_DIR = ROOT / "logs"
STATE_DIR = ROOT / "state"
REAL_STATE_DIR = ROOT / "state"    # never patched: the shared sent-today record is only used with the real state folder
EXPORT_DIR = ROOT / "exports"
SCRIPTS = ROOT / "scripts"
STATUS_PATH = ROOT / "chain_status.json"
DIALER_STATUS_PATH = ROOT / "dialer_status.json"
RUNNING_FILE = STATE_DIR / "chain.running"
PAUSE_FLAG = STATE_DIR / "pause.flag"            # panel 'Pause chain' - checked between steps
OVERRIDE_ONCE = STATE_DIR / "override_once.json"  # panel 'Allow a second run today' - one shot, consumed at start
SKIP_FLAG = STATE_DIR / "skip.flag"              # panel 'Skip step' - skips the NEXT/current chain step (between steps only)
STOP_FLAG = STATE_DIR / "stop.flag"              # panel 'Stop' - safe stop between steps; workbook left open, nothing closed
# 2026-12-01 Owner ("the dialers and the crons are two separate functions, they just use the same workbook"): a panel dialer started
# WHILE the cron chain runs is its own job - its own running file + its own stop/skip/pause flags. It never takes, reads as its own,
# or deletes chain.running, never clears the chain's flags, never refreshes and never saves (read-only export only).
DIALER_SIDE_RUNNING = STATE_DIR / "dialer.running"
DIALER_SIDE_FLAGS = {"stop": STATE_DIR / "dialer_stop.flag", "skip": STATE_DIR / "dialer_skip.flag", "pause": STATE_DIR / "dialer_pause.flag"}

# The refresh bot's sub-steps (PC2 Sheet Refresh Bot FULL_STEPS), shown one by one in the panel
REFRESH_SUBS = [
    ("downloads", "Download all sources (PrivateCompany6, PrivateCompany3, MSL, Finance)"),
    ("bob", "BOB: paste from PrivateCompany6"),
    ("bob_tag", "BOB: AX = PrivateCompany2 on every row"),
    ("privatecompany3", "PrivateCompany3BOB: paste PrivateCompany3 export"),
    ("privatecompany3_tag", "PrivateCompany3BOB: BT = PrivateCompany3 on every row"),
    ("inception", "Inception Sales"),
    ("pc2trans", "PC2 Trans"),
    ("privatecompany8", "PrivateCompany8 Trans"),
    ("schedule", "PC2 Schedule"),
    ("sync", "Sync formulas + tag check"),
    ("final_save", "Recalc + Save (workbook stays open)"),
]

CHAIN_BUILD = "2026-10-26 privatecompany2-mailin"   # recorded in every run log (traceability); bump with each change
OWNER_HOST = "HUB-PC"
OWNER_USER = "<user>"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ChainStop(Exception):
    """Hard stop: the step failed, nothing after it may run."""


class ChainIncomplete(ChainStop):
    """A bot FINISHED (ok, not stopped) but did not attempt all its rows (2026-10-17). A ChainStop, so nothing after it runs; the run
    ends as INCOMPLETE (not FAIL, never PASS). .info = the assess_completeness() dict."""

    def __init__(self, msg: str, info: dict | None = None):
        super().__init__(msg)
        self.info = info or {}


# ----------------------------------------------------------------------------- log + status
def _console(line: str) -> None:
    """Print a log line to the console window, never raising.
    2026-12-02 (Owner, item 4): since 11/25 every live chain logged 'EMAIL FAILED (UnicodeEncodeError: 'charmap' ... '\\u2713'
    in position 97)'. The summary email itself had already gone out: the crash was printing the NEXT log line ('Email sent
    ... PC2 Chain ✓ ...', the check mark at character 97) to the task's console, whose code page has no check mark. That
    exception skipped the line's file write and landed in notify()'s except. Characters the console cannot show are now
    replaced on screen only - the log file always gets the full UTF-8 line."""
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        try:
            print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)
        except Exception:  # noqa: BLE001
            pass
    except (OSError, ValueError, AttributeError):   # no / closed console (pythonw, a closed window)
        pass


class ChainLog:
    """One plain-English log file per run. Every line: 'HH:MM:SS  LEVEL  message'."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def _w(self, level: str, msg: str) -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {level:<5}  {msg}"
        _console(line)
        for attempt in range(5):
            try:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                return
            except OSError:
                time.sleep(0.2 * (attempt + 1))

    def info(self, msg: str) -> None:
        self._w("INFO", msg)

    def ok(self, msg: str) -> None:
        self._w("OK", msg)

    def warn(self, msg: str) -> None:
        self._w("WARN", msg)

    def fail(self, msg: str) -> None:
        self._w("FAIL", msg)

    def dry(self, msg: str) -> None:
        self._w("DRY", msg)

    def step(self, title: str) -> None:
        self._w("", "")
        self._w("STEP", f"==== {title} ====")


class ChainStatus:
    """chain_status.json = today's state per step (overwritten as the run moves)."""

    def __init__(self, run_id: str, kind: str, dry: bool, log_path: Path, flags: dict):
        self.path = DIALER_STATUS_PATH if kind == "dialer" else STATUS_PATH
        self.publish = False  # chain_status.json is only overwritten once the locks pass (a refused run never blanks the panel)
        self.data = {
            "date": datetime.now().strftime("%Y-%m-%d"),
            "run_id": run_id,
            "kind": kind,
            "bot_starts": "DRY RUN (would start only)" if dry else "REAL",
            "flags": flags,
            "result": "RUNNING",
            "started": _now(),
            "finished": None,
            "log": str(log_path),
            "current_step": None,
            "now": "Starting...",
            "index": 0,
            "total": 0,
            "progress": 0.0,
            "eta_seconds": None,
            "plan": [],
            "summary": {},
            "steps": [],
        }
        self.save()

    def set_plan(self, items: list[tuple[str, str]]) -> None:
        """The full planned step list (id, plain-English label) shown in the panel's left list."""
        self.data["plan"] = [{"id": i, "label": lb} for i, lb in items]
        self.data["total"] = len(items)
        self.save()

    def _plan_index(self, sid: str) -> int:
        for n, it in enumerate(self.data.get("plan") or [], start=1):
            if it["id"] == sid:
                return n
        return self.data.get("index") or 0

    def _progress(self) -> None:
        plan = [p["id"] for p in self.data.get("plan") or []]
        by_id = {s["id"]: s for s in self.data["steps"]}
        done = [by_id[i] for i in plan if i in by_id and by_id[i]["status"] not in ("pending", "running")]
        total = len(plan) or 1
        self.data["progress"] = round(len(done) / total, 3)
        secs = []
        for st in done:
            try:
                secs.append((datetime.fromisoformat(st["finished"]) - datetime.fromisoformat(st["started"])).total_seconds())
            except Exception:  # noqa: BLE001
                pass
        left = total - len(done)
        self.data["eta_seconds"] = int(sum(secs) / len(secs) * left) if secs and left else (0 if not left else None)

    def now(self, text: str) -> None:
        self.data["now"] = text
        self.save()

    def add(self, sid: str, label: str) -> dict:
        st = {"id": sid, "label": label, "status": "pending", "started": None, "finished": None, "detail": ""}
        self.data["steps"].append(st)
        self.save()
        return st

    def set(self, st: dict, status: str, detail: str = "", **extra) -> None:
        if status == "running":
            st["started"] = _now()
            self.data["current_step"] = st["id"]
            self.data["index"] = self._plan_index(st["id"])
            self.data["now"] = f"{st['label']}  (step {self.data['index']} of {self.data.get('total') or '?'})"
        elif status in ("pass", "fail", "skipped", "simulated", "dry", "test"):
            st["finished"] = _now()
            if not st.get("started"):
                st["started"] = st["finished"]
        st["status"] = status
        if detail:
            st["detail"] = detail
        st.update(extra)
        self._progress()
        self.save()

    def finish(self, result: str, error: str = "") -> None:
        self.data["result"] = result
        self.data["finished"] = _now()
        self.data["current_step"] = None
        if error:
            self.data["error"] = error
        self._progress()
        self.data["summary"] = build_summary(self.data)
        self.data["now"] = f"Finished: {result}" + (f" - {error}" if error else "") + "  (workbook left open)"
        self.save()

    def save(self) -> None:
        txt = json.dumps(self.data, indent=2, default=str)
        targets = ([self.path] if self.publish else []) + [STATE_DIR / f"chain_status_{self.data['run_id']}.json"]
        for attempt in range(5):
            try:
                for p in targets:   # 2026-10-23 review fix #3: temp + os.replace, so the panel/watchdog never read a torn file
                    tmp = p.with_name(f".{p.name}.tmp{os.getpid()}")
                    tmp.write_text(txt, encoding="utf-8")
                    os.replace(tmp, p)
                return
            except OSError:
                time.sleep(0.2 * (attempt + 1))


def build_summary(data: dict) -> dict:
    """Finish card: counts per list, rejects, files, bot results, refresh sheet rows + save time."""
    lists, refresh = [], {}
    by_id = {s["id"]: s for s in data.get("steps") or []}
    for s in data.get("steps") or []:
        if s["id"].endswith("_export"):
            base = s["id"][: -len("_export")]
            w = by_id.get(f"{base}_wait") or {}
            res = w.get("result") if isinstance(w.get("result"), dict) else {}
            lists.append({"list": s.get("sheet_actual") or s["label"], "rows": s.get("rows"), "rejected": s.get("rejected"),
                          "nf": s.get("nf"), "csv": s.get("csv"), "rejected_csv": s.get("rejected_csv"), "bot": w.get("status"),
                          "bot_detail": w.get("detail"), "bot_counts": (res or {}).get("counters")})
        if s["id"].endswith("_refresh") and s.get("sheets"):
            refresh = {"sheets": s.get("sheets"), "saved_at": s.get("saved_at"), "safety_copy": s.get("safety_copy"),
                       "workbook_left_open": True}
    return {"lists": lists, "refresh": refresh, "exports_folder": str(EXPORT_DIR / data.get("run_id", "")),
            "log": data.get("log"), "workbook_left_open": True}


class ChainSkip(Exception):
    """Panel 'Skip step': the rest of this chain step is skipped; the chain goes on with the next one."""


def check_controls(log: "ChainLog", status: "ChainStatus", where: str) -> None:
    """Between steps only (never mid-bot / mid-refresh): Stop -> safe hard stop; Pause -> wait; Skip -> ChainSkip."""
    for _ in range(2):
        if STOP_FLAG.exists():
            try:
                STOP_FLAG.unlink()
            except OSError:
                pass
            status.data["stopped_by_user"] = True
            raise ChainStop(f"Stopped from the panel ({where}). Nothing was closed - the workbook is left open.")
        if PAUSE_FLAG.exists():
            check_pause(log, status, where)
            continue
        break
    if SKIP_FLAG.exists():
        try:
            SKIP_FLAG.unlink()
        except OSError:
            pass
        raise ChainSkip(where)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _hms(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


# ----------------------------------------------------------------------------- helpers
def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def ps_run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    """Windowless PowerShell with a hard timeout; on a timeout its own process tree is ended (procsafe), never anything else."""
    return PS.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *args],
                  timeout=timeout, encoding="utf-8", errors="replace")


# 2026-10-23 review fix #1: process checks fail CLOSED. Before, a check that could not run (10/23: PowerShell hung for 6 min on
# the dying H: drive) returned [] = "nothing running" and pre-flight logged "ok". Now: retry first (same idea as
# weekend.excel_state_retry), then a native fallback that needs no new process, and only then None = "could not check".
PROBE_RETRY_WAITS = (10, 20, 30)   # seconds between looks -> 4 looks
_probe_sleep = None                # tests may inject; None = time.sleep (no real waiting under unittest/pytest)
PY_EXES = frozenset({"py.exe", "python.exe", "pythonw.exe", "pyw.exe"})


def ps_lines(script: str, timeout: int = 60) -> list[str]:
    """Run a PowerShell process query; RAISES when it could not answer (timeout, non-zero exit). An empty list is a real 'none'."""
    cp = ps_run(["-Command", "$ErrorActionPreference = 'Stop'; " + script], timeout=timeout)
    if cp.returncode != 0:
        raise RuntimeError(f"PowerShell exit {cp.returncode}: {(cp.stderr or '').strip()[:160]}")
    return [ln.strip() for ln in (cp.stdout or "").splitlines() if ln.strip()]


def no_other_python_running() -> bool:
    """Native fallback (Windows process list, starts no process): True only when NO python process exists except this one and its
    parents - then no run.py / bot_job_runner.py can be running either. False = cannot rule it out."""
    procs = PS.process_list()
    if not procs:
        return False
    mine = PS._ancestors(procs, os.getpid()) | {os.getpid()}
    return not any(n.lower() in PY_EXES and p not in mine for p, _, n in procs)


def probe_retry(look, label: str, fallback=None, log=None, waits=None) -> list[str] | None:
    """look() up to len(waits)+1 times; a look that raises is retried after a wait. Then fallback() (True = confirmed none -> []).
    Returns the lines, or None = could not check (callers treat None as 'maybe running' and fail closed)."""
    waits = tuple(PROBE_RETRY_WAITS if waits is None else waits)
    sleep = _probe_sleep or ((lambda s: None) if PW.under_test() else time.sleep)
    errors = []
    for i in range(len(waits) + 1):
        try:
            return look()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
            if log is not None:
                log.warn(f"{label} check look {i + 1} of {len(waits) + 1} could not answer ({errors[-1]})")
            if i < len(waits):
                sleep(waits[i])
    if fallback is not None:
        try:
            if fallback():
                if log is not None:
                    log.info(f"{label} check: PowerShell could not answer, but the Windows process list shows no other Python "
                             f"process - confirmed nothing running")
                return []
        except Exception as exc:  # noqa: BLE001
            errors.append(f"fallback: {type(exc).__name__}: {str(exc)[:120]}")
    if log is not None:
        log.warn(f"{label} check: COULD NOT CHECK after {len(waits) + 1} looks ({'; '.join(errors[-2:])})")
    return None


_CMD_TOKEN_RE = re.compile(r'"[^"]*"|\S+')


def _refresh_bot_dir() -> Path:
    """The PC2 Sheet Refresh Bot folder from config.json (refresh.bot_dir); falls back to the sibling folder."""
    try:
        return Path(load_config()["refresh"]["bot_dir"])
    except Exception:  # noqa: BLE001
        return ROOT.parent / "PC2 Sheet Refresh Bot"


def _refresh_lock_pid(bot_dir: Path) -> int:
    """pid in the refresh bot's own logs/run.lock (written by its run.py right after start); 0 = none/unreadable."""
    try:
        return int(json.loads((Path(bot_dir) / "logs" / "run.lock").read_text(encoding="utf-8")).get("pid") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _script_of(cmdline: str) -> str:
    """The .py script a python / py-launcher command line runs (quotes stripped), '' when there is none."""
    toks = [t.strip('"') for t in _CMD_TOKEN_RE.findall(cmdline or "")]
    for t in toks[1:]:
        if t.lower().endswith(".py"):
            return t
    return ""


def is_refresh_run_cmdline(pid: int, cmdline: str, bot_dir, lock_pid: int = 0) -> bool:
    """True only for the PC2 Sheet Refresh Bot's OWN run.py (2026-11-09 C1 fix; was a loose 'run\\.py' substring match, so
    R.D.I.R's rdir_run.py counted as a refresh and the chain waited 45 min and stopped).
    - the script's basename must be exactly run.py (rdir_run.py, myrun.py, run.pyw ... never match);
    - with a directory in the command line: that directory must be the refresh bot folder (or inside it);
    - bare / relative 'run.py' (how the chain and the .bat files launch it, cwd = bot folder): it is the refresh bot only when
      the bot's own logs/run.lock names this pid."""
    script = _script_of(cmdline)
    if not script or ntpath.basename(script).lower() != "run.py":
        return False
    folder = ntpath.dirname(script)
    if folder and ntpath.isabs(folder):
        bd = ntpath.normcase(ntpath.normpath(str(bot_dir)))
        fd = ntpath.normcase(ntpath.normpath(folder))
        return fd == bd or fd.startswith(bd.rstrip("\\") + "\\")
    return bool(lock_pid) and int(pid) == int(lock_pid)


def _filter_refresh_lines(lines: list[str], bot_dir) -> list[str]:
    lock_pid = _refresh_lock_pid(Path(bot_dir))
    out = []
    for ln in lines:
        head, _, rest = ln.strip().partition(" ")
        try:
            pid = int(head)
        except ValueError:
            pid, rest = 0, ln.strip()
        if is_refresh_run_cmdline(pid, rest.strip(), bot_dir, lock_pid):
            out.append(ln)
    return out


def refresh_processes(log=None, bot_dir=None) -> list[str] | None:
    """'pid commandline' of any running PC2 Sheet Refresh Bot run.py (read-only). None = could not check (treat as 'maybe running').
    Only the refresh bot's own run.py counts (see is_refresh_run_cmdline) - not rdir_run.py or any other *run.py."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name like 'py%'\" | "
              "Where-Object { $_.CommandLine -match 'run\\.py' } | "
              "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }")
    bd = Path(bot_dir) if bot_dir else _refresh_bot_dir()
    return probe_retry(lambda: _filter_refresh_lines(ps_lines(script), bd), "Refresh-running", no_other_python_running, log)


def pid_alive(pid: int) -> bool:
    try:
        cp = PS.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=30)
        return str(pid) in (cp.stdout or "")
    except Exception:  # noqa: BLE001
        return True


def is_owner() -> bool:
    host = (os.environ.get("COMPUTERNAME") or socket.gethostname() or "").upper()
    user = (os.environ.get("USERNAME") or getpass.getuser() or "")
    return host == OWNER_HOST and user.lower() == OWNER_USER.lower()


# ----------------------------------------------------------------------------- pause / one-shot override
def check_pause(log: ChainLog, status: "ChainStatus", where: str) -> None:
    """Panel 'Pause chain' creates state/pause.flag. The chain only pauses BETWEEN steps (never mid-bot)."""
    if not PAUSE_FLAG.exists():
        return
    log.warn(f"PAUSED from the panel ({where}). Waiting - press Resume in the panel to continue.")
    status.data["paused"] = True
    status.data["paused_at"] = where
    status.save()
    t0 = time.time()
    last = t0
    while PAUSE_FLAG.exists() and not STOP_FLAG.exists():
        time.sleep(2)
        if time.time() - last >= 300:
            last = time.time()
            log.info(f"Still paused ({_hms(time.time() - t0)})")
    status.data["paused"] = False
    status.save()
    log.info(f"RESUMED after {_hms(time.time() - t0)}")


def consume_override_once(log: ChainLog) -> bool:
    """One-shot lock override armed from the panel. Consumed (deleted) at chain start, whatever happens."""
    if not OVERRIDE_ONCE.exists():
        return False
    try:
        info = json.loads(OVERRIDE_ONCE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        info = {}
    try:
        OVERRIDE_ONCE.unlink()
    except OSError:
        pass
    if str(info.get("date")) != datetime.now().strftime("%Y-%m-%d"):
        log.warn(f"Ignored a stale one-shot lock override from {info.get('date')} (reset)")
        return False
    if not is_owner():
        log.warn("Ignored one-shot lock override: not Owner on HUB-PC (reset)")
        return False
    log.warn(f"One-shot lock override armed from the panel by {info.get('user')} at {info.get('armed_at')} - used now and reset")
    return True


# ----------------------------------------------------------------------------- state files (2026-10-23 review fix #3)
# The daily lock / progress / running files are the ONLY record of what already ran today. They live in a OneDrive folder, where
# a file can be held for a moment or caught half-written. Before: unreadable = {} = "nothing done today" (a finished cron could be
# started again), and plain write_text could leave a torn file. Now: writes go to a temp file + os.replace (never torn), reads are
# retried, and an EXISTING file that still cannot be read stops the run - it is never treated as empty.
_state_sleep = None   # tests may inject


def write_state_json(path: Path, obj) -> None:
    """Atomic write (temp file in the same folder + os.replace), retried. RAISES ChainStop when it cannot be written."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    txt = json.dumps(obj, indent=2, default=str)
    sleep = _state_sleep or time.sleep
    last = None
    for attempt in range(6):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(txt, encoding="utf-8")
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            sleep(0.25 * (attempt + 1))
    try:
        tmp.unlink()
    except OSError:
        pass
    raise ChainStop(f"could not write {path.name} ({type(last).__name__}: {last}) - the record of what ran today could not be "
                    f"saved, so the chain stops rather than risk running a cron twice")


def read_state_json(path: Path, what: str) -> dict | None:
    """None when the file does not exist. Retried; an existing file that cannot be read / parsed RAISES ChainStop."""
    path = Path(path)
    sleep = _state_sleep or time.sleep
    last = None
    for attempt in range(6):
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"not a JSON object ({type(data).__name__})")
            return data
        except (OSError, ValueError) as exc:
            last = exc
            sleep(0.25 * (attempt + 1))
    raise ChainStop(f"{what} file {path.name} exists but cannot be read ({type(last).__name__}: {last}). It records what already ran "
                    f"today, so the chain stops instead of assuming nothing ran. Check the file (OneDrive sync?), then run again.")


# ----------------------------------------------------------------------------- locks
def take_running_lock(log: ChainLog, run_id: str) -> None:
    """Only one chain/dialer process at a time."""
    if RUNNING_FILE.exists():
        try:
            info = json.loads(RUNNING_FILE.read_text(encoding="utf-8"))
            pid = int(info.get("pid") or 0)
        except Exception:  # noqa: BLE001
            info, pid = {}, 0
        if pid and pid != os.getpid() and pid_alive(pid):
            raise ChainStop(f"another chain run is in progress (pid {pid}, run {info.get('run_id')})")
        log.warn(f"Old chain.running file found (pid {pid} not alive) - taking it over")
    write_state_json(RUNNING_FILE, {"pid": os.getpid(), "run_id": run_id, "started": _now()})


def release_running_lock() -> None:
    try:
        info = json.loads(RUNNING_FILE.read_text(encoding="utf-8"))
        if int(info.get("pid") or 0) == os.getpid():
            RUNNING_FILE.unlink()
    except Exception:  # noqa: BLE001
        pass


def _running_pid_alive() -> bool:
    try:
        info = json.loads(RUNNING_FILE.read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
    except Exception:  # noqa: BLE001
        return False
    if not pid or pid == os.getpid():
        return False
    try:
        out = PS.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=15).stdout
        return str(pid) in (out or "")
    except Exception:  # noqa: BLE001
        return False


class DayProgress:
    """Which chain steps already FINISHED today (per lock kind). A resumed run skips them -
    a cron that finished today is never started again by the chain."""

    def __init__(self, kind: str):
        self.path = STATE_DIR / f"progress_{datetime.now():%Y-%m-%d}_{kind}.json"
        self.data = read_state_json(self.path, "Today's progress") or {}   # missing = nothing yet; unreadable = ChainStop

    def done(self, step_id: str, part: str) -> bool:
        return bool(self.data.get(step_id, {}).get(part))

    def mark(self, step_id: str, part: str, run_id: str) -> None:
        self.data.setdefault(step_id, {})[part] = {"run_id": run_id, "at": _now()}
        write_state_json(self.path, self.data)


def daily_lock_path(kind: str) -> Path:
    return STATE_DIR / f"daily_lock_{datetime.now():%Y-%m-%d}_{kind}.json"


def check_daily_lock(log: ChainLog, kind: str, override: bool, run_id: str) -> Path:
    """The chain runs once a day. Only Owner (HUB-PC / <user>) may override with --override-lock."""
    path = daily_lock_path(kind)
    prev = read_state_json(path, "Daily lock")   # unreadable existing lock = ChainStop (never 'resumable')
    if prev is not None:
        prev_result = str(prev.get("result") or "")
        resumable = not prev_result.startswith("PASS") and not (RUNNING_FILE.exists() and prev_result == "RUNNING"
                                                                 and _running_pid_alive())
        if resumable and not override:
            log.warn(f"Earlier '{kind}' run today did not pass (run {prev.get('run_id')}, result {prev_result or '?'}) - "
                     f"RESUMING: finished steps are skipped, only what is left runs")
            hist = prev.get("resumes", [])
            hist.append({"run_id": run_id, "at": _now()})
            prev["resumes"] = hist
            write_state_json(path, prev)
            return path
        if not override:
            raise ChainStop(
                f"DAILY LOCK: the '{kind}' chain already ran today (run {prev.get('run_id')}, "
                f"started {prev.get('started')}, result {prev.get('result')}). "
                f"Only Owner can run it again, with --override-lock."
            )
        if not is_owner():
            raise ChainStop(
                f"DAILY LOCK override refused: only {OWNER_USER} on {OWNER_HOST} may use --override-lock "
                f"(this is {os.environ.get('USERNAME')} on {os.environ.get('COMPUTERNAME')})."
            )
        log.warn(f"DAILY LOCK OVERRIDDEN by {OWNER_USER} on {OWNER_HOST} (previous run {prev.get('run_id')}, "
                 f"result {prev.get('result')}).")
        hist = prev.get("overrides", [])
        hist.append({"run_id": run_id, "at": _now()})
        prev["overrides"] = hist
        write_state_json(path, prev)
    else:
        write_state_json(path, {"run_id": run_id, "started": _now(), "result": "RUNNING", "kind": kind})
        log.info(f"Daily lock taken for today ({path.name})")
    return path


def update_daily_lock(path: Path | None, run_id: str, result: str) -> None:
    if not path:
        return
    data = read_state_json(path, "Daily lock")   # unreadable = raise: never overwrite today's record with an empty one
    if data is None:
        data = {}
    data.setdefault("runs", []).append({"run_id": run_id, "result": result, "finished": _now()})
    data["result"] = result
    write_state_json(path, data)


# ----------------------------------------------------------------------------- refresh
def wait_no_refresh(log: ChainLog, max_minutes: int, why: str) -> None:
    t0 = time.time()
    noted = 0.0
    while True:
        procs = refresh_processes(log)
        if procs == []:
            return
        waited = time.time() - t0
        what = procs[0] if procs else "could not check whether one is running (process check did not answer)"
        if waited > max_minutes * 60:
            raise ChainStop(f"an PC2 Sheet Refresh run may still be running after {max_minutes} min ({why}): {what}")
        if waited - noted >= 120 or noted == 0.0:
            log.info(f"Waiting: {'an PC2 Sheet Refresh run is in progress' if procs else what} ({why}); waited {_hms(waited)} so far")
            noted = waited or 0.001
        time.sleep(20)


def run_refresh(cfg: dict, log: ChainLog, status: ChainStatus, sid: str, label: str, skip: bool) -> None:
    st = status.add(sid, label)
    if skip:
        log.info(f"Refresh SKIPPED (--skip-refresh): using Test PC2 as it is right now")
        status.set(st, "skipped", "--skip-refresh")
        return
    rc_cfg = cfg["refresh"]
    bot_dir = Path(rc_cfg["bot_dir"])
    status_file = bot_dir / rc_cfg["status_file"]
    status.set(st, "running")
    for wait_no in range(int(rc_cfg.get("already_running_max_waits", 6)) + 1):
        wait_no_refresh(log, 45, "before starting the chain's refresh")
        started = datetime.now()
        out_path = LOG_DIR / f"refresh_{started:%Y%m%d_%H%M%S}_console.txt"
        log.info(f"Refresh START: {' '.join(rc_cfg['command'])}  (in {bot_dir})")
        t0 = time.time()
        limit = int(rc_cfg.get("timeout_minutes", 90)) * 60
        with out_path.open("w", encoding="utf-8", errors="replace") as fh:
            proc = subprocess.Popen(rc_cfg["command"], cwd=str(bot_dir), stdout=fh, stderr=subprocess.STDOUT,
                                    creationflags=NO_WINDOW)
            while proc.poll() is None:
                time.sleep(3)
                track_refresh_subs(status, st, bot_dir, rc_cfg["log_glob"], started)
                if time.time() - t0 > limit:
                    status.set(st, "fail", "refresh timed out")
                    raise ChainStop(f"Refresh did not finish within {rc_cfg.get('timeout_minutes')} min (left running, not killed)")
            rc = proc.returncode
        track_refresh_subs(status, st, bot_dir, rc_cfg["log_glob"], started)
        secs = time.time() - t0
        if rc == 3:  # another refresh already holds run.lock
            log.warn(f"Refresh said 'already running' (exit 3) - waiting {rc_cfg.get('already_running_wait_seconds')}s and trying again")
            time.sleep(int(rc_cfg.get("already_running_wait_seconds", 300)))
            continue
        # Verify: exit 0 + last_run_status.json PASS for THIS run + saved + run log says RUN PASS
        problems = []
        try:
            rs = json.loads(status_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            rs = {}
            problems.append(f"cannot read {status_file.name}: {exc}")
        if rc != 0:
            problems.append(f"exit code {rc}")
        if rs.get("result") != "PASS":
            problems.append(f"last_run_status result={rs.get('result')} error={rs.get('error')}")
        try:
            if datetime.fromisoformat(str(rs.get("started"))) < started.replace(microsecond=0) - _td(5):
                problems.append(f"last_run_status is from an older run (started {rs.get('started')})")
        except Exception:  # noqa: BLE001
            problems.append("last_run_status has no valid 'started'")
        if not rs.get("safety_copy") or rs.get("save_seconds") is None:
            problems.append("no Save recorded (safety_copy/save_seconds missing)")
        run_log = newest_run_log(bot_dir, rc_cfg["log_glob"], started)
        if run_log and "RUN PASS" not in tail_text(run_log):
            problems.append(f"{run_log.name} does not end with RUN PASS")
        if problems:
            finfo = classify_refresh_failure(rs, rc, problems, cfg)
            status.set(st, "fail", "; ".join(problems), refresh_log=str(run_log or ""), pre_paste=finfo["pre_paste"])
            log.fail(f"Refresh FAILED after {_hms(secs)}: {'; '.join(problems)}")
            log.info(f"Refresh failure check: {'BEFORE any paste or Save (nothing in the workbook changed) - safe to repeat' if finfo['pre_paste'] else 'NOT a clean before-pasting failure'}"
                     f" - {finfo['why']}" + ("; the failing source is the PrivateCompany5 PrivateCompany3 export" if finfo["privatecompany3_failed"] else ""))
            raise RefreshFailed("Refresh failed - chain stopped here (hard stop)", finfo)
        fc = check_key_formulas(log, LOG_DIR / f"key_formulas_after_refresh_{started:%Y%m%d_%H%M%S}.json")
        if not fc.get("ok"):
            problems = [f"formula check: {p}" for p in (fc.get("problems") or ["Keep filter / BOB BD-BE missing"])]
            finfo = classify_refresh_failure(rs, rc, problems, cfg)
            status.set(st, "fail", "; ".join(problems), refresh_log=str(run_log or ""), pre_paste=False)
            log.fail(f"Refresh SAVE reported PASS but formula check failed after {_hms(secs)}: {'; '.join(problems)}")
            raise RefreshFailed("Refresh failed formula check (Keep expected) - chain stopped here (hard stop)", finfo)
        att = rs.get("attempts")
        detail = (f"PASS in {_hms(secs)} (attempt {att}/{rs.get('max_attempts')}), saved, "
                  f"safety copy {Path(str(rs.get('safety_copy'))).name}")
        sheets = {}
        try:
            for r in (rs.get("attempt_details") or [{}])[-1].get("steps") or []:
                if r.get("rows") is not None:
                    sheets[r["step"]] = r["rows"]
        except Exception:  # noqa: BLE001
            pass
        status.set(st, "pass", detail, refresh_log=str(run_log or ""), sheets=sheets,
                   saved_at=rs.get("finished"), safety_copy=rs.get("safety_copy"))
        log.ok(f"Refresh PASS in {_hms(secs)} - workbook saved (attempt {att}/{rs.get('max_attempts')}). Log: {run_log.name if run_log else '?'}")
        # 2026-10-31 (Owner: links + dealer filter): the refresh's NON-FATAL steps (tagged / links / dealer / dealer_check) record a
        # 'warning' instead of failing - show each one here so it is visible in the chain log (the refresh still PASSED).
        try:
            for r in (rs.get("attempt_details") or [{}])[-1].get("steps") or []:
                if r.get("warning"):
                    log.warn(f"Refresh step warning ({r.get('step')}): {str(r.get('warning'))[:400]}")
        except Exception:  # noqa: BLE001
            pass
        return
    status.set(st, "fail", "another refresh kept holding run.lock")
    raise ChainStop("Refresh could not start: another refresh kept running (run.lock) - chain stopped")


# ----------------------------------------------------------------------------- auto-resume + PrivateCompany3BOB once a day (2026-10-15, Owner)
# 1) A refresh that failed BEFORE it pasted anything (only the pre-flight + download stage ran, nothing pasted, no Save recorded)
#    is repeated by this same process after a wait (default 20 min), at most N times per run, never after the cutoff time and
#    never for a step whose bot already started. Everything else (Excel closed / hung, a paste failed, a Save problem, a bot,
#    a row-count gate, a stop from the panel) is still a hard stop.
# 2) PrivateCompany3BOB needs ONE successful update per day. If the PrivateCompany5 PrivateCompany3 export is what failed and today's PrivateCompany3BOB paste already
#    exists in a refresh that PASSED (and Saved), the chain re-runs the refresh with --skip-privatecompany3 (the other five sheets still
#    refresh) without using up a resume.
# Config: config.json "auto_resume" (weekday chain) / profiles.weekend.auto_resume, and refresh.privatecompany3_once_per_day.
SKIP_PRIVATECOMPANY3_ARG = "--skip-privatecompany3"
DEFAULT_NO_RESUME_RX = r"(?i)(login failed|invalid (user|password|credential)|credential|password|account (is )?locked|captcha|2fa|not authori[sz]ed|config not found)"
AUTO_RESUME_DEFAULTS = {"enabled": False, "wait_minutes": 20, "max_resumes_per_run": 2, "stop_resuming_after_hhmm": "11:00",
                        "heartbeat_minutes": 5, "no_resume_error_regex": DEFAULT_NO_RESUME_RX}
PRIVATECOMPANY3_DEFAULTS = {"enabled": True, "skip_export_when_done_today": False}
RESUME_POLL_SECONDS = 2.0      # tests shrink this
_resume_sleep = time.sleep     # tests replace these two with a fake clock
_resume_now = datetime.now


def auto_resume_policy(cfg: dict) -> dict:
    return {**AUTO_RESUME_DEFAULTS, **{k: v for k, v in (cfg.get("auto_resume") or {}).items() if not str(k).startswith("_")}}


def privatecompany3_policy(cfg: dict) -> dict:
    return {**PRIVATECOMPANY3_DEFAULTS, **{k: v for k, v in ((cfg.get("refresh") or {}).get("privatecompany3_once_per_day") or {}).items()
                                 if not str(k).startswith("_")}}


def classify_refresh_failure(rs: dict, rc, problems: list[str], cfg: dict | None = None) -> dict:
    """Read the refresh bot's last_run_status.json after a FAILED refresh. pre_paste is True only when EVERY attempt the bot made
    recorded exactly 'preflight ok' then 'downloads failed' - i.e. nothing was pasted, nothing was saved, the workbook is as it
    was. privatecompany3_failed: every attempt died on the PrivateCompany5 PrivateCompany3 download (it is the first download, so it hides the others).
    resumable = pre_paste and the error is not a login / credential kind."""
    rx = auto_resume_policy(cfg or {}).get("no_resume_error_regex") or DEFAULT_NO_RESUME_RX
    err = str(rs.get("error") or "")
    info = {"pre_paste": False, "resumable": False, "privatecompany3_failed": False, "bot_error": err[:400], "why": "", "attempts": 0}
    attempts = rs.get("attempt_details") or []
    info["attempts"] = len(attempts)
    bad_status = [p for p in problems if ("older run" in p or "cannot read" in p or "no valid 'started'" in p)]
    if bad_status:
        info["why"] = "the refresh bot's status file is missing or from an older run (" + "; ".join(bad_status)[:160] + ")"
    elif not attempts:
        info["why"] = "the refresh bot recorded no attempt details"
    elif rs.get("result") != "FAIL":
        info["why"] = f"the refresh bot's result is {rs.get('result')!r}, not a finished FAIL"
    elif rs.get("safety_copy") or rs.get("save_seconds") is not None:
        info["why"] = "a Save / safety copy was recorded - the workbook was changed"
    else:
        for n, a in enumerate(attempts, start=1):
            seq = [(s.get("step"), s.get("status")) for s in (a.get("steps") or [])]
            if seq != [("preflight", "ok"), ("downloads", "failed")]:
                info["why"] = (f"attempt {n} did not fail cleanly in the download stage (it recorded "
                               f"{', '.join(f'{k} {v}' for k, v in seq) or 'nothing'}) - Excel/pre-flight, a paste or a later step was involved")
                break
        else:
            info["pre_paste"] = True
            info["why"] = "every attempt failed in the download stage, before anything was pasted or saved"
    if info["pre_paste"]:
        info["resumable"] = not re.search(rx, err)
        if not info["resumable"]:
            info["why"] += "; but the error looks like a login/credential problem, which waiting will not fix"
        marks = ("PRIVATECOMPANY3 Master Account Export", "NOT pasting PrivateCompany3BOB")
        info["privatecompany3_failed"] = all(any(m in str(a.get("error") or "") for m in marks) for a in attempts)
    return info


class RefreshFailed(ChainStop):
    """run_refresh failed and could say why. .info = classify_refresh_failure(...)."""

    def __init__(self, msg: str, info: dict | None = None):
        super().__init__(msg)
        self.info = info or {}


_SHEET_DONE_RX = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})[,.]\d+\s+\w+\s+SHEET DONE: PrivateCompany3BOB -> (.+?)(?: \(([^)]*)\))?\s*$")
_RUN_PASS_RX = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})[,.]\d+\s+\w+\s+RUN PASS \|(.*)$")
_TAB_MD_RX = re.compile(r"(?<!\d)(\d{1,2})-(\d{1,2})(?!\d)")


def privatecompany3_done_today(cfg: dict, now: datetime | None = None) -> dict | None:
    """Read-only. Did a refresh run TODAY paste PrivateCompany3BOB (tab stamped today's m-d, row count verified) AND finish with RUN PASS
    (final Save done)? Evidence = the refresh bot's own run logs (logs\\run_*.log: 'SHEET DONE: PrivateCompany3BOB -> <tab>' ... 'RUN PASS').
    The refresh bot has no per-day PrivateCompany3 marker of its own (only ITA has one), so this is how 'already updated today' is known.
    A paste that was never saved (run failed later) does NOT count. Returns the newest such update or None."""
    now = now or datetime.now()
    rc = (cfg.get("refresh") or {})
    if not rc.get("bot_dir") or not rc.get("log_glob"):
        return None
    today = f"{now:%Y-%m-%d}"
    best = None
    for path in glob.glob(str(Path(rc["bot_dir"]) / rc["log_glob"])):
        try:
            if datetime.fromtimestamp(os.path.getmtime(path)).date() < now.date():
                continue
            lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        done = None
        for ln in lines:
            m = _SHEET_DONE_RX.match(ln)
            if m and m.group(1) == today:
                tab = m.group(3).strip()
                md = _TAB_MD_RX.search(tab)
                if md and (int(md.group(1)), int(md.group(2))) == (now.month, now.day):
                    done = {"at": datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}"), "tab": tab, "export": (m.group(4) or "").strip(),
                            "log": Path(path).name}
                continue
            m = _RUN_PASS_RX.match(ln)
            if m and done is not None and m.group(1) == today:
                rows = re.search(r"\bprivatecompany3=(\d+)", m.group(3))
                cand = dict(done, rows=int(rows.group(1)) if rows else None, passed_at=f"{m.group(2)}")
                if best is None or cand["at"] > best["at"]:
                    best = cand
    return best


def _cfg_with_refresh_args(cfg: dict, extra: list[str]) -> dict:
    c = dict(cfg)
    c["refresh"] = dict(cfg["refresh"])
    c["refresh"]["command"] = list(cfg["refresh"]["command"]) + list(extra)
    return c


def _ar_state(status: "ChainStatus", pol: dict) -> dict:
    ar = status.data.setdefault("auto_resume", {})
    ar.setdefault("enabled", bool(pol["enabled"]))
    ar.setdefault("max", int(pol["max_resumes_per_run"]))
    ar.setdefault("used", 0)
    ar.setdefault("events", [])
    ar.setdefault("waiting", None)
    return ar


def _ar_event(status: "ChainStatus", log: "ChainLog", ar: dict, kind: str, step: str, text: str, warn: bool = True) -> None:
    ar["events"].append({"at": _now(), "kind": kind, "step": step, "text": text})
    (log.warn if warn else log.info)(f"AUTO-RESUME [{kind}] {text}")
    status.save()


def _retire_failed_step(status: "ChainStatus", sid: str, n: int) -> None:
    """The failed attempt's step record is renamed (<id>_try<n>, status 'skipped' + 'FAILED, then retried') so the retry can use <id>
    again and later code (data gate, 'failed at' line) only ever sees the real, latest one."""
    for s in reversed(status.data["steps"]):
        if s["id"] == sid and s.get("status") == "fail":
            s["id"] = f"{sid}_try{n}"
            s["label"] = f"{s['label']} - try {n} (failed, then retried)"
            s["detail"] = ("FAILED, then retried automatically: " + str(s.get("detail") or ""))[:400]
            s["status"] = "skipped"
            status.save()
            return


def _cutoff_dt(pol: dict, base: datetime) -> datetime:
    hh, mm = (int(x) for x in str(pol["stop_resuming_after_hhmm"]).split(":"))
    return base.replace(hour=hh, minute=mm, second=0, microsecond=0)


def resume_decision(pol: dict, ar: dict, info: dict, now: datetime, run_started: datetime | None, bot_started: bool) -> tuple[bool, str]:
    """(allowed, why not). All the rules in one place so the tests can walk through each of them."""
    if not pol.get("enabled"):
        return False, "auto-resume is switched off in config.json"
    if bot_started:
        return False, "this step's bot already started earlier today - a bot step is never re-run automatically"
    if not info.get("pre_paste"):
        return False, "this was not a clean before-pasting download failure (" + str(info.get("why") or "unknown") + ") - only those are safe to repeat"
    if not info.get("resumable"):
        return False, str(info.get("why") or "login/credential problem")
    if int(ar.get("used", 0)) >= int(pol["max_resumes_per_run"]):
        return False, f"all {int(pol['max_resumes_per_run'])} automatic resumes for this run are already used"
    resume_at = now + _td(float(pol["wait_minutes"]) * 60)
    cutoff = _cutoff_dt(pol, run_started or now)
    if resume_at > cutoff:
        return False, (f"a resume would start at {resume_at:%I:%M %p}, after the {pol['stop_resuming_after_hhmm']} cutoff "
                       f"(no automatic resumes after the cutoff, and none for a run that began after it)")
    return True, ""


def _wait_to_resume(log: "ChainLog", status: "ChainStatus", sid: str, ar: dict, minutes: float, beat_min: float, controls, why: str,
                    on_start=None) -> None:
    start = _resume_now()
    until = start + _td(minutes * 60)
    ar["waiting"] = {"step": sid, "since": start.isoformat(timespec="seconds"), "until": until.isoformat(timespec="seconds"),
                     "minutes": minutes, "reason": why}
    status.data["now"] = f"Waiting {minutes:g} min to retry the refresh (resume at {until:%I:%M %p}) - {why}"[:300]
    status.save()
    if on_start:
        on_start()
    last_beat = start
    try:
        while True:
            now = _resume_now()
            if now >= until:
                break
            controls("waiting to resume the refresh")      # Stop -> ChainStop, Pause -> waits, Skip -> ChainSkip
            if (now - last_beat).total_seconds() >= beat_min * 60:
                last_beat = now
                log.info(f"Planned wait before the automatic resume: {(until - now).total_seconds() / 60:.0f} min left "
                         f"(resume at {until:%I:%M %p})")
                status.save()
            _resume_sleep(RESUME_POLL_SECONDS)
    finally:
        ar["waiting"] = None
        status.save()


def run_refresh_resilient(cfg: dict, log: "ChainLog", status: "ChainStatus", sid: str, label: str, skip: bool,
                          controls=None, bot_started: bool = False, allow_resume: bool = True, on_event=None) -> None:
    """run_refresh + the two rules above. With auto_resume off and no PrivateCompany3 shortcut this is exactly run_refresh."""
    if skip:
        return run_refresh(cfg, log, status, sid, label, skip)
    pol = auto_resume_policy(cfg)
    wpol = privatecompany3_policy(cfg)
    controls = controls or (lambda where: check_controls(log, status, where))
    started = None
    try:
        started = datetime.fromisoformat(str(status.data.get("started")))
    except Exception:  # noqa: BLE001
        pass
    extra: list[str] = []
    privatecompany3_note: dict | None = None
    used_here = 0                       # resumes used by THIS call (the run-wide count lives in status.data['auto_resume'])
    A = lambda: _ar_state(status, pol)  # noqa: E731  - created lazily so a clean run leaves no auto_resume record at all

    def ping():
        if on_event:
            try:
                on_event()
            except Exception:  # noqa: BLE001
                pass

    if wpol.get("enabled") and wpol.get("skip_export_when_done_today"):
        done = privatecompany3_done_today(cfg)
        if done:
            extra, privatecompany3_note = [SKIP_PRIVATECOMPANY3_ARG], done
            _ar_event(status, log, A(), "privatecompany3_skip", sid,
                      f"PrivateCompany3BOB already updated today at {done['at']:%I:%M %p} (tab '{done['tab']}', saved) - skipping the PrivateCompany3 export "
                      f"for this refresh (config refresh.privatecompany3_once_per_day.skip_export_when_done_today)", warn=False)
    tries = 0
    while True:
        tries += 1
        run_cfg = _cfg_with_refresh_args(cfg, extra) if extra else cfg
        try:
            run_refresh(run_cfg, log, status, sid, label, skip)
        except RefreshFailed as exc:
            info = exc.info or {}
            # ---- rule 2: the PrivateCompany3 export failed but today's PrivateCompany3BOB update already exists -> carry on without PrivateCompany3
            if info.get("privatecompany3_failed") and not extra and wpol.get("enabled"):
                done = privatecompany3_done_today(cfg)
                if done:
                    _ar_event(status, log, A(), "privatecompany3_skip", sid,
                              f"The PrivateCompany5 PrivateCompany3 export failed ({str(info.get('bot_error'))[:140]}), but PrivateCompany3BOB was already updated today at "
                              f"{done['at']:%I:%M %p} (tab '{done['tab']}', saved by {done['log']}). One PrivateCompany3 update a day is enough, so "
                              f"PrivateCompany3BOB is OK for today - skipping PrivateCompany3 and refreshing the other sheets. This does not use up a resume.")
                    _retire_failed_step(status, sid, tries)
                    extra, privatecompany3_note = [SKIP_PRIVATECOMPANY3_ARG], done
                    ping()
                    continue
                _ar_event(status, log, A(), "privatecompany3_none", sid,
                          "The PrivateCompany5 PrivateCompany3 export failed and there is NO saved PrivateCompany3BOB update from today to fall back on - "
                          "this is treated like any other before-pasting failure.", warn=True)
            # ---- rule 1: wait, then resume this same step (only the safe kind of failure)
            ok, why_not = (False, "auto-resume is not used for this kind of run (hand-started on-demand refresh)") if not allow_resume \
                else resume_decision(pol, A() if pol.get("enabled") else {"used": 0}, info, _resume_now(), started, bot_started)
            if not ok:
                if allow_resume and pol.get("enabled"):
                    _ar_event(status, log, A(), "no_resume", sid, f"NOT resuming: {why_not}. Chain stops here.")
                    ping()
                if info.get("bot_error") and "the refresh bot said" not in str(exc):
                    raise RefreshFailed(f"{exc} - the refresh bot said: {str(info['bot_error'])[:300]}", info) from None
                raise
            ar = A()
            ar["used"] += 1
            used_here += 1
            n = ar["used"]
            short = str(info.get("bot_error") or "download failed")[:160]
            resume_at = _resume_now() + _td(float(pol["wait_minutes"]) * 60)
            _ar_event(status, log, ar, "resume", sid,
                      f"Refresh failed BEFORE pasting anything ({short}). Nothing was pasted or saved, so it is safe to repeat. "
                      f"Automatic resume {n} of {int(pol['max_resumes_per_run'])}: waiting {float(pol['wait_minutes']):g} min, then "
                      f"running this refresh again at about {resume_at:%I:%M %p}.")
            _retire_failed_step(status, sid, tries)
            ping()
            _wait_to_resume(log, status, sid, ar, float(pol["wait_minutes"]), float(pol["heartbeat_minutes"]), controls, short, on_start=ping)
            if started is not None and _resume_now() > _cutoff_dt(pol, started):
                _ar_event(status, log, ar, "no_resume", sid, f"NOT resuming: the wait ended after the {pol['stop_resuming_after_hhmm']} cutoff. Chain stops here.")
                ping()
                raise RefreshFailed(f"{exc} - the refresh bot said: {str(info.get('bot_error'))[:300]} (no resume: past the cutoff)", info) from None
            _ar_event(status, log, ar, "resumed", sid, f"Resuming now (automatic resume {n} of {int(pol['max_resumes_per_run'])}).", warn=False)
            ping()
            continue
        else:
            if extra and privatecompany3_note:
                for s in reversed(status.data["steps"]):
                    if s["id"] == sid:
                        s["privatecompany3_skipped"] = {"at": privatecompany3_note["at"].isoformat(timespec="seconds"), "tab": privatecompany3_note["tab"],
                                              "log": privatecompany3_note["log"]}
                        break
                status.save()
            if used_here:
                _ar_event(status, log, A(), "recovered", sid, f"The refresh PASSED after {used_here} automatic resume(s).", warn=False)
                ping()
            return


def track_refresh_subs(status: "ChainStatus", st: dict, bot_dir: Path, log_glob: str, since: datetime) -> None:
    """Reads the refresh bot's run log ('=== Starting X ===' / '=== Finished X ===') into st['subs'] for the panel."""
    run_log = newest_run_log(bot_dir, log_glob, since)
    if not run_log:
        return
    text = tail_text(run_log, 400000)
    subs = {}
    for sid, _lb in REFRESH_SUBS:
        if sid == "downloads":
            if "=== Pre-download OK ===" in text:
                subs[sid] = "pass"
            elif "=== Pre-download" in text:
                subs[sid] = "running"
            continue
        if f"=== Finished {sid} ===" in text:
            subs[sid] = "pass"
        elif f"=== Starting {sid} ===" in text:
            subs[sid] = "running"
    if "STEP FAILED" in text or "RUN FAIL" in text:
        for k, v in subs.items():
            if v == "running":
                subs[k] = "fail"
    if subs != st.get("subs"):
        st["subs"] = subs
        cur = next((lb for sid, lb in REFRESH_SUBS if subs.get(sid) == "running"), None)
        k = sum(1 for v in subs.values() if v == "pass")
        if cur:
            status.data["now"] = (f"Refreshing the workbook: {cur}  ({k + 1} of {len(REFRESH_SUBS)}; "
                                  f"step {status.data.get('index')} of {status.data.get('total')})")
        status.save()


def _td(seconds: float):
    from datetime import timedelta
    return timedelta(seconds=seconds)


def newest_run_log(bot_dir: Path, pattern: str, since: datetime) -> Path | None:
    files = [Path(p) for p in glob.glob(str(bot_dir / pattern))]
    files = [p for p in files if datetime.fromtimestamp(p.stat().st_mtime) >= since - _td(5)]
    return max(files, key=lambda p: p.stat().st_mtime) if files else None


def tail_text(path: Path, nbytes: int = 8000) -> str:
    try:
        with path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - nbytes))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


# ----------------------------------------------------------------------------- export
def refresh_gate_copy(cfg: dict, log: ChainLog) -> None:
    """Copy (never modify) the refresh bot's READY gate next to our export script."""
    src = Path(cfg["refresh"]["bot_dir"]) / cfg["refresh"]["gate_script"]
    dst = SCRIPTS / "pc2_excel_gate.ps1"
    if src.is_file():
        data = src.read_bytes()
        if not dst.exists() or dst.read_bytes() != data:
            dst.write_bytes(data)
            log.info(f"Copied READY gate from {src}")
    elif not dst.exists():
        raise ChainStop(f"READY gate script not found: {src}")


def bot_feed_sheets(cfg: dict) -> set[str]:
    """Sheets read by a payment-bot step of the chain (config 'chain' list) - these are exported by exact name only."""
    return {s["sheet"] for s in cfg.get("chain") or [] if isinstance(s, dict) and s.get("sheet")}



def export_sheet(cfg: dict, log: ChainLog, status: ChainStatus, step: dict, run_dir: Path) -> dict:
    st = status.add(f"{step['id']}_export", f"Export '{step['sheet']}' to CSV (read-only)")
    status.set(st, "running")
    if not isinstance(step.get("columns"), list) or not isinstance(step.get("row_mode"), str) \
            or "SET_AFTER" in str(step.get("row_mode")):
        status.set(st, "fail", "export columns/row_mode not configured")
        raise ChainStop(f"Export for '{step['sheet']}' is not configured in config.json (columns/row_mode)")
    wait_no_refresh(log, int(cfg["export"].get("wait_for_refresh_max_minutes", 45)), f"before exporting '{step['sheet']}'")
    refresh_gate_copy(cfg, log)
    now = datetime.now()
    name = step["csv_name"].format(m=now.month, d=now.day, y=now.year)
    raw_csv = run_dir / (Path(name).stem + "_raw.csv")
    job = {"workbook_name": cfg["workbook_name"], "sheet": step["sheet"], "row_mode": step["row_mode"],
           "columns": step["columns"], "out_csv": str(raw_csv),
           # 2026-10-23 review fix #4: a sheet that feeds a payment bot must match EXACTLY. The 'name ends with' fallback (meant
           # for dialer tabs like 'LIST_ID_A- Delinquent Dialer') would turn a missing 'Auth Cron' into 'Friday Auth Cron'.
           "exact_sheet": step["sheet"] in bot_feed_sheets(cfg)}
    fit_spec = step.get("row_fit_check") or {}
    if fit_spec:   # optional row-fit facts (formula cols vs data cols); the export script reports them read-only
        job["fit_check"] = {"data_cols": str(fit_spec.get("data_cols", "")), "formula_cols": col_span(fit_spec.get("formula_cols"))}
    job_file = run_dir / f"export_job_{step['id']}.json"
    job_file.write_text(json.dumps(job, indent=2), encoding="utf-8")
    ps_log = run_dir / "export_ps.log"
    cols = ", ".join(f"{c['col']}={c['header']}" for c in step["columns"])
    log.info(f"Export START: sheet '{step['sheet']}' columns {cols} (rows by {step['row_mode']})")
    t0 = time.time()
    try:
        cp = ps_run(["-File", str(SCRIPTS / "export_sheet_csv.ps1"), "-JobFile", str(job_file), "-LogPath", str(ps_log)],
                    timeout=int(cfg["export"].get("timeout_minutes", 20)) * 60)
    except subprocess.TimeoutExpired:
        status.set(st, "fail", "export timed out")
        raise ChainStop(f"Export of '{step['sheet']}' timed out")
    res = {}
    for line in (cp.stdout or "").splitlines():
        if line.startswith("EXPORT_RESULT "):
            res = json.loads(line[len("EXPORT_RESULT "):])
    if not res.get("ok"):
        err = res.get("error") or (cp.stderr or cp.stdout or "")[-600:]
        status.set(st, "fail", f"export failed: {err}")
        log.fail(f"Export of '{step['sheet']}' FAILED: {err}")
        raise ChainStop("Export failed - chain stopped here")
    row_fit_gate(step, res, log, status, st)   # no-op unless the step has row_fit_check
    final_csv, kept, rejected, rej_path, reasons = apply_row_checks(cfg, step, raw_csv, run_dir / name, log)
    secs = time.time() - t0
    detail = (f"{kept} row(s) -> {final_csv.name}; {rejected} rejected; sheet rows 2..{res['last_row']}; "
              f"Excel Saved before={res.get('saved_before')} after={res.get('saved_after')}")
    status.set(st, "pass", detail, csv=str(final_csv), rows=kept, rejected=rejected,
               rejected_csv=str(rej_path) if rej_path else "", sheet_actual=res.get("sheet_actual"),
               last_row=res.get("last_row"), error_cells=res.get("error_cells"),
               saved_before=res.get("saved_before"), saved_after=res.get("saved_after"))
    log.ok(f"Export DONE in {_hms(secs)}: '{res.get('sheet_actual')}' -> {kept} row(s) in {final_csv.name}"
           + (f"; {rejected} row(s) rejected ({reasons}) -> {rej_path.name}" if rejected else "; 0 rejected"))
    if res.get("error_cells"):
        log.warn(f"'{step['sheet']}' had {res['error_cells']} Excel error cell(s) (#N/A etc.) in the exported columns")
    if res.get("saved_before") is True and res.get("saved_after") is False:
        log.warn("Workbook Saved flag went True -> False during export (recalc?) - export itself writes nothing")
    if kept == 0:
        status.set(st, "fail", "no usable rows")
        raise ChainStop(f"'{step['sheet']}' export has 0 usable rows - chain stopped (nothing to send to the bot)")
    return {"csv": final_csv, "rows": kept, "rejected": rejected, "export": res}


# A dialer step with "row_fit_check" {"data_cols": "A:C", "formula_cols": "D:O"}
# is exported only when every D:O column has a formula in EVERY data row of A:C and nothing below it. The export itself
# is read-only, so it never fits the sheet: the refresh's fit_cron_dependents.ps1 does that ('Refresh sheets first').
def col_span(spec) -> list[str]:
    """'D:O' -> ['D', ..., 'O']; ['D', 'E'] -> ['D', 'E']; '' -> []."""
    if isinstance(spec, (list, tuple)):
        return [str(c).strip().upper() for c in spec if str(c).strip()]
    s = str(spec or "").strip().upper()
    if not s:
        return []
    if ":" not in s:
        return [s]
    a, b = (x.strip() for x in s.split(":", 1))

    def idx(col: str) -> int:
        n = 0
        for ch in col:
            if not "A" <= ch <= "Z":
                raise ValueError(f"bad column '{col}'")
            n = n * 26 + ord(ch) - 64
        return n

    def name(n: int) -> str:
        out = ""
        while n:
            n, r = divmod(n - 1, 26)
            out = chr(65 + r) + out
        return out

    lo, hi = idx(a), idx(b)
    if hi < lo:
        raise ValueError(f"bad column range '{spec}'")
    return [name(i) for i in range(lo, hi + 1)]


def dialer_row_fit_problems(step: dict, res: dict) -> list[str]:
    """[] = the formula columns cover exactly the data rows. Reads only the facts export_sheet_csv.ps1 reported."""
    fs = step.get("row_fit_check") or {}
    if not fs:
        return []
    data_cols, want = col_span(fs.get("data_cols")), col_span(fs.get("formula_cols"))
    fit = res.get("fit") or {}
    if not fit.get("checked"):
        return ["the export script did not report the row fit (scripts\\export_sheet_csv.ps1 is older than this check)"]
    last = int(fit.get("data_last_row") or 0)
    probs: list[str] = []
    if last < 2:
        probs.append(f"no data rows in {fs.get('data_cols')}")
    w = fit.get("data_width")
    if w is not None and data_cols and int(w) != len(data_cols):
        probs.append(f"the A2 data list is {int(w)} column(s) wide, expected {len(data_cols)} ({fs.get('data_cols')})")
    got = {str(c.get("col", "")).strip().upper(): c for c in (fit.get("cols") or []) if isinstance(c, dict)}
    for col in want:
        c = got.get(col)
        if c is None:
            probs.append(f"column {col} was not checked")
            continue
        lr = int(c.get("last_row") or 0)
        if lr > last:
            probs.append(f"{col} has {lr - last:,} leftover formula row(s) below the data (ends at row {lr:,}, data ends at row {last:,})")
        elif lr < last:
            probs.append(f"{col} is too short (ends at row {lr:,}, data ends at row {last:,}: {last - max(lr, 1):,} data row(s) without a formula)")
        elif not c.get("all_formulas"):
            probs.append(f"{col} has a blank or typed-over cell (not a formula) between rows 2 and {last:,}")
    return probs


def row_fit_gate(step: dict, res: dict, log: "ChainLog", status: "ChainStatus", st: dict) -> None:
    """Refuses the dialer export (ChainStop, nothing written, nothing uploaded) when D:O does not match A:C."""
    fs = step.get("row_fit_check") or {}
    if not fs:
        return
    label = step.get("label") or step.get("sheet")
    sheet = res.get("sheet_actual") or step.get("sheet")
    probs = dialer_row_fit_problems(step, res)
    last = int((res.get("fit") or {}).get("data_last_row") or 0)
    if probs:
        for p in probs:
            log.fail(f"ROW FIT: '{sheet}' {p}")
        more = f"; ... and {len(probs) - 4} more" if len(probs) > 4 else ""
        msg = (f"{label}: the {fs.get('formula_cols')} formula rows on '{sheet}' do not match the {fs.get('data_cols')} data "
               f"(data rows 2..{last:,}): " + "; ".join(probs[:4]) + more + ". Nothing was exported or uploaded. "
               f"Run it again with 'Refresh sheets first' ticked (the refresh trims/extends {fs.get('formula_cols')} to match "
               f"{fs.get('data_cols')}), then try again.")
        status.set(st, "fail", f"row fit: {fs.get('formula_cols')} does not match {fs.get('data_cols')} - nothing exported",
                   row_fit="mismatch", row_fit_problems=probs[:12], data_last_row=last)
        raise ChainStop(msg)
    n = len(col_span(fs.get("formula_cols")))
    log.ok(f"Row fit OK on '{sheet}': {fs.get('data_cols')} data rows 2..{last:,} ({last - 1:,} rows); all {n} "
           f"{fs.get('formula_cols')} formula columns end at row {last:,} with a formula in every row - nothing left over, none short")
    status.set(st, "running", "row fit OK", row_fit="ok", data_last_row=last)


def _num(s: str):
    try:
        return float(str(s).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


def privatecompany2_quote_classes(cfg: dict) -> tuple[set[str], set[str]]:
    """Classify the quotes whose FinanceAccountNumber is a loan in today's PrivateCompany2 BOB export (the refresh's own downloads).
    Returns (hits, inhouse):
      hits    = quotes on a REAL PrivateCompany2 loan (any loan status other than flat_cancel, or the policy is not Active) -> rejected
                and counted toward the max_share_before_stop limit.
      inhouse = quotes on a loan that is flat_cancel in the PrivateCompany2 BOB AND whose policy Status in the sales log is Active.
                The workbook's column BQ defines exactly these as 'Inhouse' (Owner 2026-10-15 7:15 PM), so they are NOT PrivateCompany2
                hits: not rejected, not counted toward the limit.
    Independent of the workbook: if BOB's 'PrivateCompany2' column is ever blank again, real PrivateCompany2 loans still get caught."""
    xc = cfg.get("privatecompany2_exclusion", {})
    dl = Path(xc.get("downloads_dir") or (Path.home() / "Downloads"))
    max_age_h = float(xc.get("max_file_age_hours", 20))
    bobs = sorted(dl.glob(xc.get("bob_glob", "query_result*PrivateCompany2*BOB*.csv")), key=lambda p: p.stat().st_mtime)
    sales = dl / xc.get("saleslog_name", "master_sales_log.csv")
    if not bobs or not sales.exists():
        raise ChainStop(f"PrivateCompany2 exclusion check: BOB CSV or {sales.name} missing in {dl} - cannot verify in-house list")
    for p in (bobs[-1], sales):
        age_h = (time.time() - p.stat().st_mtime) / 3600
        if age_h > max_age_h:
            raise ChainStop(f"PrivateCompany2 exclusion check: {p.name} is {age_h:.1f}h old (max {max_age_h:.0f}h) - refresh first")
    loan_status_h = xc.get("loan_status_header", "Loan Status")
    policy_status_h = xc.get("policy_status_header", "Status")
    ih_loan = {str(x).strip().lower() for x in xc.get("inhouse_loan_statuses", ["flat_cancel"])}
    ih_policy = {str(x).strip().lower() for x in xc.get("inhouse_policy_statuses", ["Active"])}
    loans: dict[str, str] = {}   # loan id -> loan status (lower-case)
    with bobs[-1].open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.reader(fh)
        head = [h.strip() for h in (next(rd, None) or [])]
        if loan_status_h not in head:
            raise ChainStop(f"PrivateCompany2 exclusion check: {bobs[-1].name} has no '{loan_status_h}' column - cannot tell cancelled loans apart")
        # 2026-10-23 review fix #5: the loan id column by NAME (was 'column 1'); a missing column stops instead of silently
        # matching nothing (which reported 0% PrivateCompany2 and let real PrivateCompany2 loans through)
        loan_h = xc.get("loan_id_header", "Loan")
        if loan_h not in head:
            raise ChainStop(f"PrivateCompany2 exclusion check: {bobs[-1].name} has no '{loan_h}' column - cannot match loans")
        li, si = head.index(loan_h), head.index(loan_status_h)
        for row in rd:
            if li < len(row) and row[li].strip():
                loans[row[li].strip()] = (row[si].strip().lower() if si < len(row) else "")
    hits: set[str] = set()
    inhouse: set[str] = set()
    with sales.open(newline="", encoding="utf-8-sig", errors="ignore") as fh:
        dr = csv.DictReader(fh)
        missing = [h for h in (policy_status_h, "FinanceAccountNumber", "QuoteId") if h not in (dr.fieldnames or [])]
        if missing:
            raise ChainStop(f"PrivateCompany2 exclusion check: {sales.name} has no {missing} column(s) - cannot match quotes to PrivateCompany2 loans")
        for row in dr:
            acc = (row.get("FinanceAccountNumber") or "").strip()
            if acc and acc in loans:
                q = (row.get("QuoteId") or "").strip()
                pol = (row.get(policy_status_h) or "").strip().lower()
                if loans[acc] in ih_loan and pol in ih_policy:
                    inhouse.add(q)
                else:
                    hits.add(q)
    inhouse -= hits   # a quote seen both ways is treated as a real PrivateCompany2 hit (conservative)
    if len(loans) < 1000:
        raise ChainStop(f"PrivateCompany2 exclusion check: {bobs[-1].name} has only {len(loans)} loans - looks wrong")
    return hits, inhouse


def privatecompany2_quote_ids(cfg: dict) -> set[str]:
    """Real PrivateCompany2 hits only (cancelled-but-Active loans are in-house, see privatecompany2_quote_classes)."""
    return privatecompany2_quote_classes(cfg)[0]


def apply_row_checks(cfg: dict, step: dict, raw_csv: Path, final_csv: Path, log=None):
    """Row-level problems fail ONLY that row: it goes to *_REJECTED.csv with a reason; the rest goes to the bot.
    (Both bots reject the WHOLE file on one bad row - blank id/amount, dealer not store 2/3, Auth amount > cap limited price.)"""
    rules = cfg.get("row_checks", {}).get(step.get("row_checks") or "", None)
    with raw_csv.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    # In-house list must never contain PrivateCompany2 loans (BOB 'PrivateCompany2' blank once let 953 of 2,081 through, 2026-10-12).
    # Loans that are flat_cancel in BOB with an Active policy ARE in-house by design (workbook column BQ) - never hits.
    pc2_quotes, pc2_inhouse = privatecompany2_quote_classes(cfg) if step.get("exclude_privatecompany2_loans") else (set(), set())
    if step.get("exclude_privatecompany2_loans") and rows and rules:
        idh = rules["id_header"]
        hits = sum(1 for r in rows if str(r.get(idh, "")).strip() in pc2_quotes)
        excluded = sum(1 for r in rows if str(r.get(idh, "")).strip() in pc2_inhouse)
        limit = float(cfg.get("privatecompany2_exclusion", {}).get("max_share_before_stop", 0.05))
        pct = 100.0 * hits / len(rows)
        if hits / len(rows) > limit:
            raise ChainStop(f"'{step['sheet']}': {hits} of {len(rows)} rows ({pct:.2f}%) are PrivateCompany2 loans vs limit {limit * 100:g}% "
                            f"({excluded} cancelled-but-Active loan(s) already excluded as in-house) - "
                            f"the sheet is wrong (check BOB 'PrivateCompany2' column); nothing sent to the bot")
        if log is not None:
            log.info(f"PrivateCompany2 check '{step['sheet']}': {hits} of {len(rows)} rows ({pct:.2f}%) are real PrivateCompany2 loans vs limit "
                     f"{limit * 100:g}% - OK. {excluded} cancelled-but-Active loan(s) (flat_cancel + Active policy) "
                     f"excluded as in-house, not counted as PrivateCompany2 hits and not rejected")
    good, bad, reasons = [], [], {}
    good_row_nos: list[int] = []   # sheet row of each good row (phone dedupe report)
    seen_ids: set[str] = set()   # weekend profile: reject_duplicate_ids
    for row_no, r in enumerate(rows, start=2):  # row_no = sheet row (blank rows are not exported, so this is exact unless some were skipped)
        why = []
        if pc2_quotes and rules and str(r.get(rules["id_header"], "")).strip() in pc2_quotes:
            why.append("PrivateCompany2 loan (in BOB) - not in-house")
        for h in headers:
            if str(r.get(h, "")).startswith("#ERR:"):
                why.append(f"Excel error in {h}")
        dc = step.get("dialer_checks")
        if dc:  # on-demand dialer lists: a failed contact lookup (NF) or an unusable phone never goes to the dialer
            nfv = str(dc.get("nf_value", "NF")).strip().upper()
            # 2026-11-02 Owner: the dialer is for active customers - a CANCELED contract is never dialed. The sheet's status column
            # (XLOOKUP of Inception Sales Status) is read at export time, so anyone who cancels drops off on the next export.
            rs = dc.get("reject_status") or {}
            rs_values = {str(v).strip().lower() for v in (rs.get("values") or [])}
            # 2026-11-02 Owner: people paying through PrivateCompany2 / PrivateCompany3 have a form of payment, just not in PrivateCompany1 - they are LABELED on
            # the sheet (dialer_checks.label_header, e.g. "Paying - PrivateCompany2") and left out of the file, kept in _REJECTED with the label.
            lab_h = dc.get("label_header")
            lab = str(r.get(lab_h, "")).strip() if lab_h else ""
            if lab.upper() == nfv:
                lab = ""
            if rs_values and str(r.get(rs.get("header", "status"), "")).strip().lower() in rs_values:
                why.append("canceled contract")
            elif lab:
                why.append(f"labeled: {lab}")
            elif any(str(r.get(h, "")).strip().upper() == nfv for h in headers):
                why.append("NF: contact info not found")
            else:
                ph = str(r.get(dc.get("phone_header", "phone"), ""))
                digits = re.sub(r"\D", "", ph)
                if len(digits) == 11 and digits.startswith("1"):
                    digits = digits[1:]
                if len(digits) != 10:
                    why.append(f"bad phone '{ph}'")
        # Weekend-profile extras (2026-10-15). Each is OFF unless the step sets it, so the weekday chain is unchanged.
        if step.get("reject_nf") and any(str(r.get(h, "")).strip().upper() == "NF" for h in headers):
            why.append("NF: lookup not found")
        if rules and (step.get("numeric_id") or step.get("reject_duplicate_ids")):
            id0 = str(r.get(rules["id_header"], "")).strip()
            if id0 and step.get("numeric_id") and not re.fullmatch(r"\d+", id0):
                why.append(f"non-numeric {rules['id_header']} '{id0}'")
            if id0 and step.get("reject_duplicate_ids"):
                if id0 in seen_ids:
                    why.append(f"duplicate {rules['id_header']}")
                seen_ids.add(id0)
        if rules:
            idv = str(r.get(rules["id_header"], "")).strip()
            amt = str(r.get(rules["amount_header"], "")).strip()
            if not idv:
                why.append(f"blank {rules['id_header']}")
            n = _num(amt)
            if n is None or n <= 0:
                why.append(f"bad Amount '{amt}'")
            elif rules.get("max_amount") and n > float(rules["max_amount"]):
                why.append(f"Amount {amt} over ${rules['max_amount']:.0f}")
            if rules.get("dealer_header"):
                dv = str(r.get(rules["dealer_header"], "")).strip()
                if not dv:
                    why.append("blank Dealer")
                elif rules.get("allowed_dealers_lower") and dv.lower() not in rules["allowed_dealers_lower"]:
                    why.append(f"Dealer '{dv}' not store 2/3")
        if why:
            r2 = dict(r)
            r2["Reject Reason"] = "; ".join(why)
            if step.get("dialer_checks"):
                r2["Sheet Row"] = row_no
            bad.append(r2)
            for w in why:
                key = w.split("'")[0].strip()
                reasons[key] = reasons.get(key, 0) + 1
        else:
            good.append(r)
            good_row_nos.append(row_no)
    good = dedupe_dialer_phones(step, headers, good, good_row_nos, bad, reasons, final_csv, log)
    drop = {str(c) for c in ((step.get("dialer_checks") or {}).get("drop_columns") or [])}
    out_headers = [h for h in headers if h not in drop]
    with final_csv.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=out_headers, extrasaction="ignore")
        w.writeheader()
        w.writerows(good)
    rej_path = None
    if bad:
        rej_path = final_csv.with_name(final_csv.stem + "_REJECTED.csv")
        with rej_path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=headers + ["Reject Reason"] + (["Sheet Row"] if step.get("dialer_checks") else []))
            w.writeheader()
            w.writerows(bad)
    reason_txt = ", ".join(f"{k}: {v}" for k, v in reasons.items())
    return final_csv, len(good), len(bad), rej_path, reason_txt


def dialer_phone_cols(step: dict) -> list[str]:
    """Phone columns to de-duplicate for a dialer list: step 'dedupe_phone_columns', else dialer_checks.phone_header.
    [] = not a dialer list (the cron steps are never deduped)."""
    cols = [str(c) for c in (step.get("dedupe_phone_columns") or [])]
    dc = step.get("dialer_checks")
    if dc and not cols:
        cols = [str(dc.get("phone_header", "phone"))]
    return cols


def dedupe_dialer_phones(step: dict, headers: list[str], good: list[dict], good_row_nos: list[int], bad: list[dict],
                         reasons: dict, final_csv: Path, log=None) -> list[dict]:
    """Owner 2026-10-20: a dialer file never has the same telephone number twice.
    Keep rule: the FIRST row in sheet order keeps the number; later rows with the same number (any format: with or without punctuation,
    a leading 1) are moved to *_REJECTED.csv as "duplicate phone '<number>' (same number as sheet row N)"
    and listed in <run>\\_dialer_dedupe\\<file> - phone duplicates removed.csv. Blank/invalid numbers are not matched
    (the bad-phone check handles them). Final assert: ChainStop if any number still repeats - nothing is written/sent."""
    cols = dialer_phone_cols(step)
    if not cols:
        return good
    res = PD.dedupe_rows(good, headers, cols, row_numbers=good_row_nos, id_key=(step.get("dialer_checks") or {}).get("id_header"))
    for x in res.removed:
        if x["action"] != PD.ACTION_REMOVED:
            continue
        r2 = dict(x["row"])
        r2["Reject Reason"] = f"duplicate phone '{x['phone']}' (same number as sheet row {x['kept_row_number']})"
        if step.get("dialer_checks"):
            r2["Sheet Row"] = x["row_number"]
        bad.append(r2)
        reasons["duplicate phone"] = reasons.get("duplicate phone", 0) + 1
    side = PD.write_removed_csv(PD.removed_sidecar_path(final_csv), res, headers) if res.removed else None
    if log is not None:
        log.info(f"'{step.get('sheet')}' {res.summary()}" + (f" -> {side.parent.name}\\{side.name}" if side else ""))
    try:
        PD.assert_no_duplicate_phones(res.rows, cols, f"'{step.get('sheet')}' export")
    except PD.DuplicatePhoneError as exc:
        raise ChainStop(f"{exc} Nothing was sent.") from exc
    return res.rows


# ----------------------------------------------------------------------------- bots
def locate_bot(cfg: dict, log: ChainLog, bot_id: str, csv_headers: list[str] | None) -> dict:
    """Read-only discovery: manifest/adapter read as TEXT; nothing imported, nothing started."""
    b = cfg["bots"][bot_id]
    hub = Path(cfg["command_center"]["hub_dist"])
    folder = hub / b["folder"]
    adapter = folder / b["adapter"]
    manifest_p = folder / b["manifest"]
    found = {"bot_id": bot_id, "name": b["name"], "folder": str(folder), "adapter": str(adapter),
             "confirmed": bool(b.get("confirmed")), "problems": []}
    if not folder.is_dir():
        found["problems"].append(f"bot folder missing: {folder}")
        return found
    try:
        man = json.loads(manifest_p.read_text(encoding="utf-8"))
        found["manifest_id"] = man.get("id")
        found["version"] = man.get("version")
        found["manifest_inputs"] = [i.get("key") for i in man.get("inputs", [])]
        req = (man.get("input_scan") or {}).get("required_columns") or []
        found["required_columns"] = req
        if csv_headers is not None:
            low = {h.strip().lower() for h in csv_headers}
            missing = [c for c in req if c.strip().lower() not in low]
            if missing:
                found["problems"].append(f"export CSV missing required column(s) {missing}")
    except Exception as exc:  # noqa: BLE001
        found["problems"].append(f"cannot read manifest: {exc}")
    try:
        src = adapter.read_text(encoding="utf-8", errors="replace")
        for needle in b.get("adapter_must_contain", []):
            if needle not in src:
                found["problems"].append(f"adapter.py no longer contains {needle!r}")
        found["adapter_calls_chrome_cleanup"] = "emit_chrome_cleanup" in src or "FrameworkBotAdapter" in src
    except Exception as exc:  # noqa: BLE001
        found["problems"].append(f"cannot read adapter.py: {exc}")
    for rel in b.get("config_files_must_exist", []):  # existence only - contents (credentials) are never read
        if not (folder / rel).is_file():
            found["problems"].append(f"missing {rel}")
    if not b.get("confirmed"):
        found["problems"].append("bot NOT confirmed by Owner (cannot be started for real)")
    return found


def check_python_deps(cfg: dict, log: ChainLog) -> list[str]:
    mods = cfg["command_center"].get("python_deps_required", [])
    code = ("import importlib.util,json;"
            f"print(json.dumps({{m: importlib.util.find_spec(m) is not None for m in {mods!r}}}))")
    try:
        cp = PS.run([*cfg["command_center"]["python_cmd"], "-c", code], timeout=60)
        res = json.loads((cp.stdout or "{}").strip().splitlines()[-1])
        return [m for m, ok in res.items() if not ok]
    except Exception as exc:  # noqa: BLE001
        return [f"(check failed: {exc})"]


def _read_text_safe(path: Path, limit: int = 2_000_000) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")[-limit:]
    except Exception:  # noqa: BLE001
        return ""


def _count_csv_rows(path: Path) -> int | None:
    try:
        with Path(path).open(newline="", encoding="utf-8-sig") as fh:
            return max(0, sum(1 for _ in csv.reader(fh)) - 1)
    except Exception:  # noqa: BLE001
        return None


def assess_completeness(cfg: dict, bot_id: str, res: dict, export_rows, complete: Path | None, runner_log: Path | None) -> dict:
    """Did the bot really ATTEMPT its rows? (2026-10-17: Auth Cron lost its 12 browsers to another app's global Chrome cleanup, logged
    'Progress stall ... forcing incomplete worker wind-down' + 'Discarded 358 leftover queue item(s)', and still ended ok:true -
    359 of 1,398 rows were never attempted and the chain said PASS.)  Read-only; sources, the worst one wins:
      * the bot's own counters (Total / Attempted / Remaining) from its result,
      * its finish message '... (N never attempted - re-run remaining rows ...)',
      * the runner log: 'Discarded N leftover queue item(s)' and 'Progress stall',
      * (only when there are no counters) the rows in the COMPLETE csv vs the rows the chain sent.
    INCOMPLETE = never attempted > max_unattempted_pct of the rows, OR the bot logged discarded leftover queue items.
    A smaller shortfall is only a warning. config.json -> completeness {enabled, max_unattempted_pct, stop_bots}."""
    cc = cfg.get("completeness") or {}
    info = {"enabled": bool(cc.get("enabled", False)), "incomplete": False, "stop": False, "bot_id": bot_id, "total": 0, "attempted": 0,
            "never": 0, "pct": 0.0, "discarded": 0, "stalled": False, "reasons": [], "warning": "", "text": ""}
    if not info["enabled"]:
        return info
    counters = (res or {}).get("counters") or {}

    def _i(v):
        try:
            return int(float(str(v).replace(",", "")))
        except (TypeError, ValueError):
            return None
    total = _i(counters.get("Total")) or _i(export_rows) or 0
    attempted = _i(counters.get("Attempted"))
    nevers = []
    if total and attempted is not None:
        nevers.append(total - attempted)
    if total and _i(counters.get("Remaining")):
        nevers.append(_i(counters.get("Remaining")))
    m = re.search(r"(\d[\d,]*)\s+never attempted", str((res or {}).get("message") or ""))
    if m:
        nevers.append(_i(m.group(1)))
    logtxt = _read_text_safe(runner_log) if runner_log else ""
    dm = re.findall(r"Discarded\s+(\d[\d,]*)\s+leftover queue", logtxt)
    discarded = sum(_i(x) or 0 for x in dm)
    stalled = "Progress stall" in logtxt
    if discarded:
        nevers.append(discarded)
    if attempted is None and complete is not None:   # no counters: compare the COMPLETE csv with what was sent
        rows_done = _count_csv_rows(complete)
        if rows_done is not None and total:
            nevers.append(total - rows_done)
    never = max([0] + [n for n in nevers if n is not None])
    if total:
        never = min(never, total)
    pct = (never / total * 100.0) if total else 0.0
    info.update(total=total, attempted=max(0, total - never), never=never, pct=round(pct, 2), discarded=discarded, stalled=stalled)
    limit = float(cc.get("max_unattempted_pct", 2.0))
    if discarded:
        info["reasons"].append(f"the bot logged 'Discarded {discarded:,} leftover queue item(s)'")
    if stalled:
        info["reasons"].append("the bot logged 'Progress stall - forcing incomplete worker wind-down'")
    if never and pct > limit:
        info["reasons"].append(f"{pct:.1f}% of the rows were not attempted (limit {limit:g}%)")
    if discarded or (never and pct > limit):
        info["incomplete"] = True
        info["stop"] = bot_id in (cc.get("stop_bots") or [])
        info["text"] = (f"INCOMPLETE: {never:,} of {total:,} rows never attempted ({pct:.1f}%) - "
                        + "; ".join(info["reasons"]) + ". The bot itself reported success.")
    elif never:
        info["warning"] = f"{never:,} of {total:,} rows not attempted ({pct:.1f}%, within the {limit:g}% allowance)"
    return info


def incomplete_summary(data: dict) -> str:
    """One line for the run's reason / alerts from status.data['incomplete'] (a list of assess_completeness dicts)."""
    return " | ".join(f"{i.get('bot_name') or i.get('bot_id')}: {i.get('text')}" for i in data.get("incomplete") or [])


def live_bot_notifications(cfg: dict, bot_id: str, real: bool, now: datetime | None = None) -> dict:
    """LIVE starts only (2026-10-17, Owner: "the bots should function and act like they normally do"): the bot sends its OWN
    results email (its config.ini [email]) and its OWN Twilio completion text, exactly as from Command Center. Returns the job keys
    to force, or {} (nothing forced) for a practice / dry-run / test / non-real_start start, a bot not listed, or enabled=false -
    in all of those the job keeps the config.json values (send_email / send_sms false)."""
    n = cfg.get("bot_own_notifications") or {}
    if not real or not n.get("enabled", False) or bot_id not in (n.get("bots") or []):
        return {}
    send_sms = bool(n.get("send_sms", True))
    # 2026-10-22 (Owner): quiet hours for texts (config sms_quiet_hours, 21:00-07:00). The bot's own Twilio texts are decided when
    # the bot STARTS: a bot started inside the quiet hours sends no text (skipped, not held). Its results email still goes out.
    if send_sms and _SMS().in_quiet_hours(cfg.get("sms_quiet_hours"), now):
        send_sms = False
    return {"send_email": bool(n.get("send_email", True)), "send_sms": send_sms}


def run_bot(cfg: dict, log: ChainLog, status: ChainStatus, step: dict, export: dict, run_dir: Path, dry_flag: bool,
            practice_reason: str | None = None, on_launch=None) -> None:
    """on_launch() (2026-10-23 review fix #7): called once every pre-start check has passed (bot located + verified, CSV columns,
    python modules), right before the runner is launched (real) or the WOULD START line (practice). The caller records 'bot_started'
    there - not earlier - so a check that fails before launch never locks the cron out for the day."""
    bot_id = step["bot"]
    b = cfg["bots"][bot_id]
    if step.get("name") and step["name"] != b.get("name"):   # main chain: two steps share the Auth Cron bot - say which list it is
        b = {**b, "name": f"{step['name']} ({b['name']} bot)"}
    st_loc = status.add(f"{step['id']}_locate", f"Locate {b['name']}")
    status.set(st_loc, "running")
    with Path(export["csv"]).open(newline="", encoding="utf-8") as fh:
        headers = next(csv.reader(fh), [])
    found = locate_bot(cfg, log, bot_id, headers)
    hard = [p for p in found["problems"] if "NOT confirmed" not in p] if found["confirmed"] else []
    if not found["confirmed"]:
        for p in found["problems"]:
            log.warn(f"{b['name']}: {p}")
    if hard:
        status.set(st_loc, "fail", "; ".join(found["problems"]), **{k: v for k, v in found.items() if k != "problems"})
        log.fail(f"Locate {b['name']} FAILED: {'; '.join(found['problems'])}")
        raise ChainStop(f"Could not verify {b['name']} - chain stopped")
    status.set(st_loc, "pass", f"{found['folder']} (manifest {found.get('manifest_id')} v{found.get('version')})",
               **{k: v for k, v in found.items() if k != "problems"})
    log.ok(f"Found {b['name']}: {found['folder']} | manifest id {found.get('manifest_id')} v{found.get('version')} "
           f"| inputs {found.get('manifest_inputs')} | CSV columns OK {found.get('required_columns')}")
    if not found["confirmed"]:
        log.warn(f"{b['name']}: this bot is NOT confirmed - it can only be dry-run")

    job = dict(b.get("job", {}))
    job["csv_path"] = str(export["csv"])
    job["output_dir"] = str(Path(export["csv"]).parent)
    complete = (Path(export["csv"]).with_name(Path(export["csv"]).stem + b["complete_suffix"])
                if b.get("complete_suffix") else None)
    real = bool(cfg.get("real_start")) and bool(b.get("real_start")) and bool(b.get("confirmed")) and not dry_flag
    py = " ".join(cfg["command_center"]["python_cmd"])
    runner_cmd = (f'{py} "{ROOT / "bot_job_runner.py"}" --adapter "{found["adapter"]}" --job "<job.json>" '
                  f'--result "<result.json>" --log "<runner.log>"')

    st_start = status.add(f"{step['id']}_start", f"Start {b['name']} ({export['rows']} rows)")
    st_wait = status.add(f"{step['id']}_wait", f"Wait for {b['name']} to finish")
    if not real:
        why = []
        if dry_flag:
            why.append("--dry-run")
        if not cfg.get("real_start"):
            why.append('config "real_start": false')
        if not b.get("real_start"):
            why.append(f'bots.{bot_id}.real_start false')
        if not b.get("confirmed"):
            why.append("bot not confirmed")
        if practice_reason:      # main chain: the exact switch that keeps this step in practice (e.g. main_chain.steps.<id>.real_start false)
            why = [practice_reason]
        if on_launch is not None:
            on_launch()
        log.dry(f"WOULD START {b['name']} now  ({', '.join(why)})")
        log.dry(f"   csv      = {job['csv_path']}  ({export['rows']} rows)")
        log.dry(f"   entry    = {found['adapter']}  ->  adapter.validate(job) then adapter.start(job, event_queue)")
        log.dry(f"   via      = {runner_cmd}")
        log.dry(f"   inputs   = {json.dumps({k: v for k, v in job.items() if k not in ('csv_path', 'output_dir')})}")
        log.dry(f"   finished = runner exits after the adapter's 'done' event"
                + (f" + {complete.name} exists" if complete is not None else " (no COMPLETE file in this mode - counters checked)"))
        status.set(st_start, "dry", f"WOULD START with {export['rows']} rows", csv=job["csv_path"], job=job,
                   entry=found["adapter"])
        log.dry(f"Wait-until-finished SKIPPED (simulated 'finished' - in a real run the chain waits here up to "
                f"{b.get('finish_timeout_minutes')} min before the next step)")
        status.set(st_wait, "simulated", "dry run - no bot was started")
        return

    # ---------------- REAL START (only when every switch is on) ----------------
    missing = check_python_deps(cfg, log)
    if missing:
        status.set(st_start, "fail", f"python modules missing: {missing}")
        raise ChainStop(f"Cannot start {b['name']}: python modules missing {missing}")
    forced = live_bot_notifications(cfg, bot_id, real)      # real is True here (the dry path returned above)
    if forced:
        job.update(forced)
        if not forced.get("send_sms") and bool((cfg.get("bot_own_notifications") or {}).get("send_sms", True)):
            log.info(f"{b['name']}: started inside the text quiet hours ({_SMS().quiet_label(cfg.get('sms_quiet_hours'))}) - "
                     f"its own Twilio texts are skipped for this run (the results email still goes out)")
        log.info(f"{b['name']}: LIVE start - the bot sends its own results email (its config.ini [email]) and its own Twilio "
                 f"completion text, like Command Center (config bot_own_notifications)")
    job_file = run_dir / f"job_{step['id']}.json"
    result_file = run_dir / f"result_{step['id']}.json"
    runner_log = run_dir / f"runner_{step['id']}.log"
    progress_file = run_dir / f"progress_{step['id']}.json"
    job_file.write_text(json.dumps({"job": job, "safety": b.get("runner_safety", {})}, indent=2), encoding="utf-8")
    cmd = [*cfg["command_center"]["python_cmd"], str(ROOT / "bot_job_runner.py"), "--adapter", found["adapter"],
           "--job", str(job_file), "--result", str(result_file), "--log", str(runner_log),
           "--progress", str(progress_file)]
    log.info(f"STARTING {b['name']} for real: {export['rows']} rows from {Path(job['csv_path']).name}")
    status.set(st_start, "running")
    if on_launch is not None:
        on_launch()          # recorded BEFORE the launch: if the chain dies right after, the bot still counts as started
    proc = subprocess.Popen(cmd, cwd=str(found["folder"]), creationflags=NO_WINDOW)
    status.set(st_start, "pass", f"started (runner pid {proc.pid})", runner_pid=proc.pid, csv=job["csv_path"], job=job)
    log.ok(f"{b['name']} STARTED (runner pid {proc.pid}). Runner log: {runner_log}")
    status.set(st_wait, "running", progress=str(progress_file), total=export["rows"])
    t0 = time.time()
    limit = int(b.get("finish_timeout_minutes", 240)) * 60
    last_note = 0.0
    stall_warned = False
    while proc.poll() is None:
        el = time.time() - t0
        if el > limit:
            status.set(st_wait, "fail", f"still running after {_hms(el)} (left running, not killed)")
            raise ChainStop(f"{b['name']} did not finish within {_hms(limit)} - chain stopped (bot left running)")
        if el - last_note >= 300:
            last_note = el
            try:   # 2026-10-23 review fix #9: the runner marks a run STALLED (no bot event for a long time); report it, never kill
                ph = json.loads(progress_file.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                ph = {}
            if ph.get("phase") == "stalled" and not stall_warned:
                stall_warned = True
                status.set(st_wait, "running", progress=str(progress_file), total=export["rows"], stalled_since=ph.get("stalled_since"))
                log.warn(f"{b['name']} looks STALLED: no event from the bot since {ph.get('stalled_since')} ({ph.get('done', 0)} of "
                         f"{ph.get('total', '?')} rows). It is left running - never killed. Check its runner log: {runner_log}")
            elif ph.get("phase") != "stalled" and stall_warned:
                stall_warned = False
                log.info(f"{b['name']} is sending events again - no longer stalled")
            prog = ""
            try:
                prog = tail_text(runner_log, 400).strip().splitlines()[-1]
            except Exception:  # noqa: BLE001
                pass
            log.info(f"Waiting for {b['name']}: {_hms(el)} so far. {prog}")
        time.sleep(10)
    try:
        res = json.loads(result_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        res = {"ok": False, "message": "runner wrote no result file"}
    secs = time.time() - t0
    if not res.get("ok") or res.get("stopped") or (complete is not None and not complete.exists()):
        why = res.get("message") or f"exit {proc.returncode}"
        if complete is not None and not complete.exists():
            why += f"; {complete.name} not found"
        status.set(st_wait, "fail", why, result=res)
        log.fail(f"{b['name']} did NOT finish cleanly after {_hms(secs)}: {why}")
        raise ChainStop(f"{b['name']} failed - chain stopped")
    comp = assess_completeness(cfg, bot_id, res, export.get("rows"), complete, runner_log)
    if comp["incomplete"]:   # the bot said ok, but rows were never attempted: NOT a pass (2026-10-17)
        comp["step_id"], comp["bot_name"] = step["id"], b["name"]
        status.set(st_wait, "fail", f"finished in {_hms(secs)} but {comp['text']}", result=res,
                   complete_csv=str(complete or ""), incomplete=comp)
        status.data.setdefault("incomplete", []).append(comp)
        status.save()
        log.fail(f"{b['name']} FINISHED in {_hms(secs)} but INCOMPLETE - {comp['text']}")
        log.info(f"   counts: {json.dumps(res.get('counters') or {})}")
        log.info(f"   results: {complete or job['output_dir']}")
        if comp["stop"]:
            raise ChainIncomplete(f"{comp['text']} ({b['name']} - chain stopped; nothing after it was started. "
                                  f"Results so far: {complete.name if complete is not None else job['output_dir']})", comp)
        log.warn(f"{b['name']}: alert only - the run continues and will end as INCOMPLETE, not PASS")
        return
    if comp.get("warning"):
        log.warn(f"{b['name']}: {comp['warning']}")
    status.set(st_wait, "pass", f"finished in {_hms(secs)}: {res.get('message')}", result=res,
               complete_csv=str(complete or ""))
    log.ok(f"{b['name']} FINISHED in {_hms(secs)}: {res.get('message')}")
    log.info(f"   counts: {json.dumps(res.get('counters') or {})}")
    log.info(f"   results: {complete or job['output_dir']}")




def save_cfg(cfg: dict) -> dict:
    return dict((cfg.get("main_chain") or {}).get("workbook_save") or {})


















































































def _ps_run(args: list[str], timeout: int, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update({k: str(v) for k, v in (env_extra or {}).items()})
    return PS.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *args],
                  timeout=timeout, encoding="utf-8", errors="replace", env=env)











def check_key_formulas(log: "ChainLog | None" = None, out_path: Path | None = None, timeout: int = 120) -> dict:
    """Read-only Test PC2 check: PC2 1 + Dialer!A2 must have * BB="Keep" (2026-11-20, was BE), BOB BD/BE present, LIST_ID_A A1 and CC B2/C2/M2 intact.
    2026-11-11 (Owner): the chain itself must enforce the Keep filter, not only the refresh bot."""
    script = SCRIPTS / "check_key_formulas.ps1"
    dest = Path(out_path) if out_path else (LOG_DIR / f"key_formulas_{datetime.now():%Y%m%d_%H%M%S}.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not script.is_file():
        data = {"ok": False, "problems": [f"{script} is missing"]}
    else:
        try:
            ps_run(["-File", str(script), str(dest)], timeout=timeout)
        except subprocess.TimeoutExpired:
            data = {"ok": False, "problems": [f"check_key_formulas.ps1 timed out after {timeout}s"]}
            if log:
                log.fail("Formula check FAILED: " + data["problems"][0])
            return data
        try:
            data = json.loads(dest.read_text(encoding="utf-8-sig"))
        except Exception as exc:  # noqa: BLE001
            data = {"ok": False, "problems": [f"unreadable result ({exc})"]}
    probs = data.get("problems") or (["failed"] if not data.get("ok") else [])
    if log:
        if data.get("ok"):
            log.info('Formula check OK: PC2 1 + Dialer!A2 has BB="Keep"; BOB BD/BE present')
        else:
            log.fail("Formula check FAILED: " + "; ".join(str(x) for x in probs))
    return data

def save_workbook_once(ecfg: dict, e: dict, save_dir: Path) -> dict:
    fc = check_key_formulas(None, save_dir / "key_formulas_before_save.json")
    if not fc.get("ok"):
        return {"ok": False, "error": "formula check (Keep expected): " + "; ".join(str(x) for x in (fc.get("problems") or ["failed"]))}
    summ = save_dir / "final_save_summary.json"
    env = {"FINAL_SAVE_SUMMARY": str(summ), "WORKBOOK_PATH": ecfg["workbook_name"],
           "SAFETY_COPY_DIR": e.get("safety_copy_dir") or ""}
    try:
        cp = _ps_run(["-File", str(SCRIPTS / "final_save_once.ps1")], timeout=int(e.get("save_timeout_minutes", 20)) * 60, env_extra=env)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "save timed out"}
    try:
        data = json.loads(summ.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        data = {}
    ok = cp.returncode == 0 and bool(data.get("ok")) and data.get("saved") is not False
    return {"ok": ok, "exit": cp.returncode, "saved": data.get("saved"), "safety_copy": data.get("safety_copy"),
            "error": "" if ok else (data.get("message") or f"exit {cp.returncode}")}










COMPANY_EMAIL_DOMAIN = "@example.com"


def _dialer_recipients_off(to, cc, off):
    """2026-11-10 Owner (panel More > Dialers > 'Dialer email: who gets it'): config.json dialer_email.recipients_off = the
    UNTICKED people - they get no dialer email (the dialer-button emails). Empty/missing = everybody.
    An empty To borrows the first remaining CC. Returns (to, cc, removed)."""
    off = {str(a).strip().lower() for a in (off or []) if str(a).strip()}
    removed = [a for a in list(to) + list(cc) if a.lower() in off]
    to = [a for a in to if a.lower() not in off]
    cc = [a for a in cc if a.lower() not in off and a.lower() not in {t.lower() for t in to}]
    if not to and cc:
        to, cc = [cc[0]], cc[1:]
    return to, cc, removed


def _dialer_recipients_merge(to, cc, de):
    """2026-11-10 Owner ('manual add emails and remove them from that screen'): config.json dialer_email.extra_to / extra_cc =
    people added in the panel, dialer_email.removed = people removed there. Both dialer emails. Empty/missing = unchanged."""
    de = de or {}
    def clean(xs):
        return [str(a).strip() for a in (xs or []) if str(a).strip()]
    removed = {a.lower() for a in clean(de.get("removed"))}
    out_to, out_cc, seen = [], [], set()
    for dst, xs in ((out_to, clean(to) + clean(de.get("extra_to"))), (out_cc, clean(cc) + clean(de.get("extra_cc")))):
        for a in xs:
            if a.lower() not in seen and a.lower() not in removed:
                seen.add(a.lower())
                dst.append(a)
    return out_to, out_cc








def csv_data_rows(path: Path) -> tuple[int, list[str]]:
    """(data rows with at least one non-blank cell, header) of the exported CSV."""
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.reader(fh)
        head = next(rd, [])
        return sum(1 for r in rd if any(str(c).strip() for c in r)), head


def _sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()





















def _under_test_mode() -> bool:
    return "unittest" in sys.modules and any(m.startswith("test_") for m in list(sys.modules))


def _smtp_deliver(ecfg: dict, prof: dict, to: list[str], subject: str, body: str, attach: Path | None,
                     cc: list[str] | None = None, html: str | None = None) -> dict:
    """Bot_Report SMTP (the bot config.ini [email], read at send time, never printed). Returns the receipt fields."""
    if _under_test_mode():
        raise RuntimeError("real SMTP refused inside the test suite")
    import configparser
    import smtplib
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid
    n = prof.get("notify") or {}
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(Path(ecfg["command_center"]["hub_dist"]) / n["smtp_config_rel"], encoding="utf-8")
    em = cp["email"]
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = em.get("from_email", "bot-report@example.com")
    msg["To"] = ", ".join(to)
    if cc:   # 2026-11-02 dialer-button emails CC Manager + Owner; other callers pass no cc
        msg["Cc"] = ", ".join(cc)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="example.com")
    msg.set_content(body, cte="base64")
    if html:   # 2026-11-19 dialer list emails: HTML pivot + the same table as the plain-text part (everything else unchanged)
        html = html.encode("ascii", "xmlcharrefreplace").decode("ascii")   # 2026-12-02: HTML part is pure ASCII (non-ASCII -> &#NNN;), base64 below
        msg.add_alternative(html, subtype="html", cte="base64")
    # 2026-10-27: attached as a generic file (like the scrape bot's own emails) - sent as text/csv, Ops Lead's copy arrived
    # without the file (the mail system treated the text part as message text). Outlook still opens .csv in Excel.
    if attach is not None:   # 2026-11-20: the CC Daily Snapshot email has NO attachment (attach=None)
        msg.add_attachment(Path(attach).read_bytes(), maintype="application", subtype="octet-stream", filename=Path(attach).name)
    with smtplib.SMTP(em.get("smtp_host"), int(em.get("smtp_port", "587")), timeout=120) as s:
        if em.get("use_tls", "true").lower() in ("1", "true", "yes", "on"):
            s.starttls()
        s.login(em.get("smtp_user"), em.get("smtp_password"))
        refused = s.send_message(msg) or {}
    return {"from": msg["From"], "message_id": msg["Message-ID"], "refused": sorted(refused),
            "accepted": [a for a in list(to) + list(cc or []) if a not in refused]}


def _alert_owner(ecfg: dict, prof: dict, log: "ChainLog", subject: str, body: str) -> bool:
    if _under_test_mode():
        log.warn(f"(test) alert NOT sent: {subject}")
        return False
    return _W().notify(ecfg, prof, log, True, subject, body, problem=True)   # 2026-11-11: end-step alerts are problems -> Manager too






def shared_dir_for(cfg: dict, state_dir: Path | None = None) -> Path | None:
    """The shared sent-today folder (C:\\PC2 Workbook\\_control or \\\\HUB-PC\\PC2Workbook\\_control) for a real run;
    a stand-in inside the state folder in use when STATE_DIR is patched (tests) - see shared_sends.resolve."""
    return SS.resolve(cfg, Path(state_dir or STATE_DIR), REAL_STATE_DIR)






















def _b64_text_part(text: str, subtype: str):
    import base64
    from email.mime.text import MIMEText
    text = text.encode("ascii", "xmlcharrefreplace").decode("ascii") if subtype == "html" else text.encode("ascii", "replace").decode("ascii")
    part = MIMEText("", subtype, "us-ascii")
    del part["Content-Transfer-Encoding"]
    part.set_payload(base64.encodebytes(text.encode("ascii")).decode("ascii"))
    part["Content-Transfer-Encoding"] = "base64"
    return part










E2_ID = "privatecompany2_mailin"
E2_SOURCE_STEPS = ("privatecompany2_collection", "auth_cron")


def _PC2M():
    import privatecompany2_mailin as PC2M   # pure logic (no Excel / Chrome / network)
    return PC2M


def e2_mode(ecfg: dict) -> str:
    blk = (ecfg.get("main_chain") or {}).get("privatecompany2_mailin")
    if not isinstance(blk, dict):
        return "off"
    if blk.get("enabled") is False:      # 2026-10-26 panel switch (More > Safety > PrivateCompany2 Mail-In): enabled false = OFF
        return "off"
    m = str(blk.get("mode", "off")).strip().lower()
    return m if m in ("off", "practice", "live") else "invalid"


def e2_cfg(ecfg: dict) -> dict:
    return _PC2M().settings((ecfg.get("main_chain") or {}).get("privatecompany2_mailin"))


def e2_is_live(ecfg: dict, live: bool) -> tuple[bool, str]:
    e = e2_cfg(ecfg)
    bid = e["bot"]
    b = (ecfg.get("bots") or {}).get(bid) or {}
    why = []
    if not live:
        why.append("practice run")
    if not ecfg.get("real_start"):
        why.append('config "real_start": false')
    if not b.get("real_start"):
        why.append(f"bots.{bid}.real_start false")
    if not b.get("confirmed"):
        why.append("bot not confirmed")
    if e2_mode(ecfg) != "live":
        why.append(f"main_chain.privatecompany2_mailin.mode is {e2_mode(ecfg)}")
    return (not why), ", ".join(why)


def e2_plan(ecfg: dict) -> list[tuple[str, str]]:
    if e2_mode(ecfg) == "off":
        return []
    return [(f"{E2_ID}_input", "E2: today's PrivateCompany2 Collection + Auth Cron results + Auth Cron Loan Ids"),
            (f"{E2_ID}_sheet", "E2: Paste into 'PrivateCompany2 Mail-In' (safety copy first) + read the sheet's decisions"),
            (f"{E2_ID}_check", "E2: Sheet vs Python + whole-list limits"),
            (f"{E2_ID}_locate", "E2: Locate PrivateCompany2 Loan Mod"),
            (f"{E2_ID}_start", "E2: Start PrivateCompany2 Loan Mod (mail-in payments of the PrivateCompany2 amount)"),
            (f"{E2_ID}_wait", "E2: Wait for PrivateCompany2 Loan Mod to finish"),
            (f"{E2_ID}_record", "E2: Ledger + 'PrivateCompany2 Mail-In History' + run record")]


def e2_refusals(ecfg: dict, e: dict) -> list[str]:
    """Config problems that make E2 refuse to start the bot at all (practice reports them too). Read-only."""
    bid = e["bot"]
    b = (ecfg.get("bots") or {}).get(bid)
    if not isinstance(b, dict):
        return [f"bots.{bid} is not in config.json"]
    job, safety, out = b.get("job") or {}, b.get("runner_safety") or {}, []
    if safety.get("scope_chrome_cleanup_to_this_run") is not True:
        out.append(f"bots.{bid}.runner_safety.scope_chrome_cleanup_to_this_run is not true - the PrivateCompany2 Loan Mod adapter is a "
                   f"FrameworkBotAdapter whose own finish cleanup closes every bot Chrome on the PC; E2 only runs it with PID-only cleanup")
    if job.get("allow_same_day_apply"):
        out.append(f"bots.{bid}.job.allow_same_day_apply is true - the global same-day override is never used by E2")
    if job.get("allow_over_escalation_limit") and float(e["escalation_limit"]) <= float(e.get("escalation_cap_limited_price", 0.0)):
        out.append(f"bots.{bid}.job.allow_over_escalation_limit is true while main_chain.privatecompany2_mailin.escalation_limit is "
                   f"{e['escalation_limit']} - only Owner changes both together")
    if job.get("ignore_same_day_declined") is not True:
        out.append(f"bots.{bid}.job.ignore_same_day_declined is not true - the morning's PrivateCompany2 decline would block every loan")
    if job.get("headless") is not True:
        out.append(f"bots.{bid}.job.headless is not true (no bot windows)")
    if job.get("scan_only"):
        out.append(f"bots.{bid}.job.scan_only is true - E2 live posting needs it off")
    return out


def e2_bot_problems(ecfg: dict, found: dict) -> list[str]:
    """Installed bot checks (from locate_bot's read-only look): version pin + the opt-in switch exists."""
    e = e2_cfg(ecfg)
    want = (((ecfg.get("main_chain") or {}).get("bots") or {}).get(e["bot"]) or {}).get("expected_version")
    out = []
    # 2026-11-29 Owner: a version change is a warning, not a stop - the version mismatch is no longer returned as a problem
    # (the chain's pre-flight logs it as a WARN); only the missing-feature check below still refuses.
    if "ignore_same_day_declined" not in (found.get("manifest_inputs") or []):
        out.append("the installed PrivateCompany2 Loan Mod does not support ignore_same_day_declined (needs v1.2.13)")
    return out


def e2_other_loanmod_running(log=None) -> list[str] | None:
    """'pid name' of any process whose command line runs the PrivateCompany2 Loan Mod bot folder (read-only; nothing is closed).
    None = could not check (E2 then refuses to start). Command Center's own runs live inside Command Center.exe and cannot be
    seen here - the chain's time slot (after Auth Cron, before 8 AM) is the guard for those."""
    script = ("Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match '\\\\PrivateCompany2 Loan Mod\\\\' } | "
              "ForEach-Object { \"$($_.ProcessId) $($_.Name)\" }")
    if PW.under_test() or _under_test_mode():
        return None       # tests patch this function; unpatched = "could not check" = E2 refuses to start the bot
    me = str(os.getpid())
    lines = probe_retry(lambda: ps_lines(script), "PrivateCompany2 Loan Mod", None, log)
    return None if lines is None else [ln for ln in lines if ln.split()[0] != me]


def e2_sources(ecfg: dict, status: "ChainStatus", run_dir: Path, prog=None, now: datetime | None = None) -> tuple[dict, list[str]]:
    """The exact files of TODAY's privatecompany2_collection and auth_cron runs: this run's folder when the step finished in this run,
    else the run DayProgress recorded as 'bot_done' today (a resumed run). Never a glob. ({key: Path}, [problems])."""
    now = now or datetime.now()
    steps = {s["id"]: s for s in ecfg.get("chain") or []}
    bots = ecfg.get("bots") or {}
    have = {s["id"]: s for s in status.data.get("steps") or []}
    out, probs = {}, []
    for sid in E2_SOURCE_STEPS:
        step = steps.get(sid)
        if not step:
            probs.append(f"chain step '{sid}' is not in config.json")
            continue
        w = have.get(f"{sid}_wait") or {}
        if w.get("status") == "pass":
            d = Path(run_dir)
        elif prog is not None and prog.done(sid, "bot_done"):
            d = EXPORT_DIR / str(prog.data[sid]["bot_done"]["run_id"])
        else:
            probs.append(f"{step.get('name') or sid} did not finish in a live run today - nothing to match")
            continue
        stem = Path(str(step["csv_name"]).format(m=now.month, d=now.day, y=now.year)).stem
        suffix = (bots.get(step["bot"]) or {}).get("complete_suffix") or ""
        out[f"{sid}_complete"] = d / (stem + suffix)
        if sid == "auth_cron":
            side = next(iter(e2_side_exports_for(ecfg, step)), None)
            if not side:
                probs.append("main_chain.privatecompany2_mailin.side_export (step auth_cron) is missing in config.json")
            else:
                out["auth_cron_loanids"] = d / str(side["csv_name"]).format(m=now.month, d=now.day, y=now.year)
    for k, p in out.items():
        if "inhouse" in p.name.lower():
            probs.append(f"{k}: {p.name} is an Auth Inhouse file - E2 reads Auth Cron only")
        elif not p.is_file():
            probs.append(f"{k}: {p} not found")
        elif datetime.fromtimestamp(p.stat().st_mtime).date() != now.date():
            probs.append(f"{k}: {p.name} is not from today (written {datetime.fromtimestamp(p.stat().st_mtime):%m/%d %H:%M})")
    return out, probs


def _e2_powershell(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    """The ONLY way E2 / the side export start PowerShell. Refused inside the test suite (tests patch this)."""
    if PW.under_test() or _under_test_mode():
        raise RuntimeError("real PowerShell (Excel) refused inside the test suite")
    return _ps_run(args, timeout=timeout)


def e2_side_exports_for(ecfg: dict, step: dict) -> list[dict]:
    """main_chain.privatecompany2_mailin.side_export when this chain step is its 'step' (auth_cron) and E2 is not off. Kept in the E2 block, so
    the weekday 'chain' steps in config.json stay exactly as they were."""
    if e2_mode(ecfg) == "off":
        return []
    spec = ((ecfg.get("main_chain") or {}).get("privatecompany2_mailin") or {}).get("side_export")
    return [spec] if isinstance(spec, dict) and spec.get("step") == step.get("id") else []


def run_side_exports(ecfg: dict, log: "ChainLog", status: "ChainStatus", step: dict, run_dir: Path, main_export: dict,
                     specs: list[dict] | None = None) -> None:
    """Extra READ-ONLY exports of the same sheet right after the step's normal export (same refresh, same moment). E2: 'Auth Cron'
    C:F -> 'Auth Cron M.D_LOANIDS.csv'. Never raises: a failure only means E2 will skip with the reason; the cron is unaffected."""
    for spec in (specs if specs is not None else step.get("side_exports") or []):
        now = datetime.now()
        sid = str(spec.get("id") or "side")
        rec = {"ok": False, "step": step["id"], "csv": "", "rows": 0, "error": ""}
        try:
            name = str(spec["csv_name"]).format(m=now.month, d=now.day, y=now.year)
            out_csv = run_dir / name
            job = {"workbook_name": ecfg["workbook_name"], "sheet": step["sheet"], "row_mode": step["row_mode"],
                   "columns": spec["columns"], "out_csv": str(out_csv), "exact_sheet": True}
            jf = run_dir / f"export_job_{sid}.json"
            jf.write_text(json.dumps(job, indent=2), encoding="utf-8")
            cp = _e2_powershell(["-File", str(SCRIPTS / "export_sheet_csv.ps1"), "-JobFile", str(jf), "-LogPath", str(run_dir / "export_ps.log")],
                                timeout=int(ecfg["export"].get("timeout_minutes", 20)) * 60)
            res = {}
            for line in (cp.stdout or "").splitlines():
                if line.startswith("EXPORT_RESULT "):
                    res = json.loads(line[len("EXPORT_RESULT "):])
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or (cp.stderr or cp.stdout or "")[-300:])
            main_last = ((main_export or {}).get("export") or {}).get("last_row")
            rec.update(ok=True, csv=str(out_csv), rows=int(res.get("written_rows") or 0), last_row=res.get("last_row"), main_last_row=main_last)
            if main_last is not None and res.get("last_row") != main_last:
                rec.update(ok=False, error=f"side export read rows 2..{res.get('last_row')} but the main export read 2..{main_last}")
            (log.ok if rec["ok"] else log.warn)(f"Side export '{step['sheet']}' {', '.join(c['col'] for c in spec['columns'])} -> {name}: "
                                                f"{rec['rows']} row(s)" + (f" - {rec['error']}" if rec["error"] else " (read-only)"))
        except subprocess.TimeoutExpired:
            rec["error"] = "side export timed out"
            log.warn(f"Side export {sid} timed out - E2 will skip (the cron is not affected)")
        except Exception as exc:  # noqa: BLE001 - never stops the cron
            rec["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            log.warn(f"Side export {sid} FAILED - E2 will skip (the cron is not affected): {rec['error']}")
        status.data.setdefault("side_exports", {})[sid] = rec
        status.save()


def _e2_ps(script: str, job: dict, e2_dir: Path, name: str, marker: str, timeout_min: float) -> dict:
    jf = e2_dir / f"{name}_job.json"
    jf.write_text(json.dumps(job, indent=2, default=str), encoding="utf-8")
    try:
        cp = _e2_powershell(["-File", str(SCRIPTS / script), "-JobFile", str(jf), "-LogPath", str(e2_dir / f"{name}.log")],
                            timeout=int(float(timeout_min) * 60))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"{script} timed out"}
    for line in (cp.stdout or "").splitlines():
        if line.startswith(marker + " "):
            return json.loads(line[len(marker) + 1:])
    return {"ok": False, "error": (cp.stderr or cp.stdout or f"exit {cp.returncode}")[-600:]}


def e2_write_sheet(ecfg: dict, e: dict, job: dict, e2_dir: Path) -> dict:
    return _e2_ps("write_privatecompany2_mailin.ps1", job, e2_dir, "write_privatecompany2_mailin", "WRITE_RESULT", e.get("write_timeout_minutes", 10))


def e2_append_history(ecfg: dict, e: dict, rows: list[dict], e2_dir: Path) -> dict:
    job = {"workbook_name": ecfg["workbook_name"], "history_sheet": e["history_sheet"], "rows": rows}
    return _e2_ps("append_privatecompany2_mailin_history.ps1", job, e2_dir, "append_privatecompany2_mailin_history", "HISTORY_RESULT",
                  e.get("write_timeout_minutes", 10))


def run_e2(ecfg: dict, prof: dict, log: "ChainLog", status: "ChainStatus", run_dir: Path, args, live: bool, run_id: str,
           prog=None, sms=None) -> dict:
    """The E2 end step. NEVER raises (except Ctrl+C): its outcome goes to status.data['e2'] and the crons keep their result."""
    mode = e2_mode(ecfg)
    out = {"enabled": mode != "off", "mode": mode.upper(), "result": "SKIPPED", "detail": "", "live": False, "started": _now()}
    if mode == "off":
        out["detail"] = "main_chain.privatecompany2_mailin.mode is off"
        status.data["e2"] = out
        return out
    if getattr(args, "only", "") or getattr(args, "skip_refresh", False):
        out["detail"] = "test run (--only / --skip-refresh) - E2 not run"
        status.data["e2"] = out
        return out
    t0 = time.time()
    n_inc = len(status.data.get("incomplete") or [])
    log.step("E2: PrivateCompany2 Mail-In - Auth Cron processed + PrivateCompany2 declined (same Loan Id) -> PrivateCompany2 Loan Mod mail-in of the PrivateCompany2 amount")
    try:
        if mode == "invalid":
            raise ChainStop(f"main_chain.privatecompany2_mailin.mode is {((ecfg.get('main_chain') or {}).get('privatecompany2_mailin') or {}).get('mode')!r} "
                            f"- must be off, practice or live")
        out.update(_run_e2(ecfg, prof, log, status, run_dir, live, run_id, prog, out))
    except ChainStop as exc:
        out.update(result="FAIL", detail=str(exc))
        log.fail(f"E2 FAILED (the crons are not affected; nothing posted unless the report says so): {exc}")
    except Exception as exc:  # noqa: BLE001
        import traceback
        out.update(result="FAIL", detail=f"{type(exc).__name__}: {exc}")
        log.fail(f"E2 CRASHED (the crons are not affected): {type(exc).__name__}: {exc}")
        for ln in traceback.format_exc().splitlines():
            log.fail("   " + ln)
    finally:
        inc = status.data.get("incomplete") or []
        if len(inc) > n_inc:      # an incomplete Loan Mod run is an E2 problem, never the crons' INCOMPLETE
            out.setdefault("incomplete", inc[n_inc:])
            status.data["incomplete"] = inc[:n_inc]
    out["seconds"] = round(time.time() - t0)
    out["finished"] = _now()
    if out["result"].startswith("FAIL") and mode == "live":
        try:
            subj, body = _snapshot(f"PC2 CRON CHAIN E2 PrivateCompany2 Mail-In - {out['result']} - {datetime.now():%m/%d/%Y}",
                                   "\n".join(e2_report_lines({"e2": out})) + f"\n\nChain run: {run_id}\n",
                                   lambda SE: SE.e2_alert(out, run_id, out.get("started") or _now()))
            out["alert_sent"] = bool(_alert_owner(ecfg, prof, log, subj, body))
        except Exception as exc:  # noqa: BLE001
            log.warn(f"E2 alert failed: {type(exc).__name__}: {exc}")
    if sms and out.get("live") and out.get("posted") is not None:
        try:
            sms.send("bot_finished", f"PC2 chain: PrivateCompany2 mail-in posted {out.get('posted', 0)} (${out.get('posted_total', 0):,.2f}), "
                                     f"skipped {out.get('skipped', 0)}.", key=f"bot_finished:{E2_ID}")
        except Exception:  # noqa: BLE001
            pass
    status.data["e2"] = out
    status.save()
    (log.ok if out["result"].startswith(("PASS", "SKIPPED", "PRACTICE")) else log.warn)(
        f"E2 {out['result']} in {_hms(out['seconds'])}: {out.get('detail', '')}")
    return out


def _run_e2(ecfg: dict, prof: dict, log: "ChainLog", status: "ChainStatus", run_dir: Path, live: bool, run_id: str, prog,
            out_live: dict) -> dict:
    PC2M = _PC2M()
    e = e2_cfg(ecfg)
    real, why_not = e2_is_live(ecfg, live)
    out_live["live"] = real
    mode_lbl = "LIVE" if real else "PRACTICE"
    out: dict = {"live": real, "mode": mode_lbl}
    now = datetime.now()
    # ---- 1. input files (exact names of today's runs)
    st = status.add(f"{E2_ID}_input", "E2: today's PrivateCompany2 Collection + Auth Cron results + Auth Cron Loan Ids")
    status.set(st, "running")
    src, probs = e2_sources(ecfg, status, run_dir, prog, now)
    out["sources"] = {k: str(v) for k, v in src.items()}
    if probs:
        status.set(st, "skipped", "; ".join(probs))
        return {**out, "result": "SKIPPED", "detail": "nothing matched: " + "; ".join(probs)}
    privatecompany2 = PC2M.read_privatecompany2_complete(src["privatecompany2_collection_complete"])
    auth = PC2M.read_auth_complete(src["auth_cron_complete"])
    lids = PC2M.read_loanids(src["auth_cron_loanids"])
    out["source_sha256"] = {k: _sha256(v) for k, v in src.items()}
    biggest = max(len(privatecompany2), len(auth), len(lids))
    if biggest > int(e["max_paste_rows"]):
        status.set(st, "fail", f"{biggest:,} rows > max_paste_rows {e['max_paste_rows']}")
        raise ChainStop(f"a source file has {biggest:,} rows, more than max_paste_rows {e['max_paste_rows']} - nothing posted")
    pre = PC2M.decide_all(auth, lids, privatecompany2, None, e, now.date(), [])
    out.update(privatecompany2_rows=len(privatecompany2), auth_rows=len(auth), loanid_rows=len(lids), candidates=len(pre))
    status.set(st, "pass", f"PrivateCompany2 {len(privatecompany2):,} rows, Auth Cron {len(auth):,} rows ({len(pre)} processed), Loan Ids {len(lids):,} rows")
    log.ok(f"E2 input: PrivateCompany2 COMPLETE {len(privatecompany2):,}, Auth Cron COMPLETE {len(auth):,} ({len(pre)} processed), Loan Id map {len(lids):,}")
    if not pre:
        return {**out, "result": "PASS (nothing to post)", "detail": "0 Auth Cron rows were processed today - nothing to match, Test PC2 not touched"}
    refusals = e2_refusals(ecfg, e)
    if refusals:
        out["refusals"] = refusals
        raise ChainStop("REFUSED - " + "; ".join(refusals))
    e2_dir = Path(run_dir) / E2_ID
    e2_dir.mkdir(parents=True, exist_ok=True)
    # ---- 2. the sheet: paste the three blocks (safety copy first), formulas decide, read back
    wait_no_refresh(log, int(ecfg["export"].get("wait_for_refresh_max_minutes", 45)), "before the E2 PrivateCompany2 Mail-In write")
    refresh_gate_copy(ecfg, log)
    st = status.add(f"{E2_ID}_sheet", f"E2: Paste into '{e['sheet']}' (safety copy first) + read the sheet's decisions")
    status.set(st, "running")
    job = {"workbook_name": ecfg["workbook_name"], "sheet": e["sheet"], "safety_copy_dir": save_cfg(ecfg).get("safety_copy_dir") or "",
           "max_paste_rows": int(e["max_paste_rows"]), "calc_timeout_s": int(float(e.get("write_timeout_minutes", 10)) * 60 * 0.6),
           "bob_prefix": e["bob_sheet_prefix"], "bob_loan_header": e["bob_loan_header"], "bob_approved_header": e["bob_approved_header"],
           "privatecompany2": [{k: r[k] if k != "amount" else r["amount_text"] for k in ("loan_id", "amount", "dealer", "status", "time")} for r in privatecompany2],
           "loanids": [{k: r[k] if k != "amount" else r["amount_text"] for k in ("loan_id", "quote_id", "policy_no", "amount")} for r in lids],
           "auth": [{k: r[k] if k != "amount" else r["amount_text"] for k in ("quote_id", "amount", "status", "time")} for r in auth],
           "stamp": {"run_id": run_id, "written_at": f"{now:%m/%d/%Y %I:%M %p} CT", "mode": mode_lbl,
                     "python_count": len(PC2M.qualifying(pre, "sheet_decision")), "fee": float(e["auth_fee"]),
                     "cap": float(e["privatecompany2_cap"]), "esc": float(e["escalation_limit"])}}
    wr = e2_write_sheet(ecfg, e, job, e2_dir)
    out["write"] = {k: wr.get(k) for k in ("ok", "error", "sheet_actual", "safety_copy", "safety_copy_bytes", "written", "calc_done")}
    if wr.get("written") or wr.get("safety_copy"):
        out_live["wrote_workbook"] = out["wrote_workbook"] = bool(wr.get("written"))
    if not wr.get("ok"):
        status.set(st, "fail", str(wr.get("error"))[:300])
        raise ChainStop(f"'{e['sheet']}' write/read failed: {wr.get('error')} - nothing posted")
    sres = wr.get("result") or {}
    bob = {PC2M.norm_id(k): PC2M.to_count(v) for k, v in (sres.get("bob") or {}).items()}
    status.set(st, "pass", f"pasted PrivateCompany2 {wr['written'].get('privatecompany2')}, Loan Ids {wr['written'].get('loanids')}, Auth {wr['written'].get('auth')}; "
                           f"sheet decisions {len(sres.get('decisions') or [])}; BOB tab '{sres.get('bob_sheet')}'; safety copy {wr.get('safety_copy')}")
    # ---- 3. Python decides with the same BOB counts; compare row for row; whole-list limits
    st = status.add(f"{E2_ID}_check", "E2: Sheet vs Python + whole-list limits")
    status.set(st, "running")
    ledger_path = ROOT / e["ledger_path"]
    rows = PC2M.decide_all(auth, lids, privatecompany2, bob, e, now.date(), PC2M.read_ledger(ledger_path))
    sheet_rows = list(sres.get("decisions") or [])
    sheet_bot = [[b.get("loan_id"), b.get("amount"), b.get("dealer")] for b in sres.get("bot_input") or []]
    srows = [r for r in sheet_rows if str(r.get("decision", "")).strip() != PC2M.NONE]
    for r, sr in zip(rows, srows):
        r["sheet_seen"] = sr.get("decision")
    diffs = PC2M.compare_with_sheet(rows, sheet_rows, sheet_bot)
    bob_tab = str(sres.get("bob_sheet") or "")
    if bob_tab and bob_tab not in str(sres.get("ad_formula_bob") or ""):
        diffs.append(f"the AD formula does not point at the workbook's BOB tab '{bob_tab}'")
    PC2M.write_decisions(e2_dir / "decisions_python.csv", rows)
    with (e2_dir / "decisions_sheet.csv").open("w", newline="", encoding="utf-8") as fh:
        cols = ["quote_id", "loan_id", "quote_rows", "amount", "dealer", "status", "privatecompany2_rows", "auth_amount", "diff", "approved", "decision", "auth_rows"]
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(sheet_rows)
    sm = PC2M.summary(rows)
    out.update(candidates=sm["candidates"], qualify=sm["qualify"], total=sm["total"], would_post=sm["would_post"], skips=sm["skips"],
               sheet_python_diffs=diffs[:20])
    sanity = PC2M.sanity_problems(rows, e)
    chain_build = CHAIN_BUILD
    lm_version = ""
    try:
        man = json.loads((Path(ecfg["command_center"]["hub_dist"]) / ecfg["bots"][e["bot"]]["folder"] / ecfg["bots"][e["bot"]]["manifest"]).read_text(encoding="utf-8"))
        lm_version = str(man.get("version") or "")
    except Exception:  # noqa: BLE001
        pass
    q = PC2M.qualifying(rows)
    bot_csv = PC2M.write_bot_csv(e2_dir / e["csv_name"].format(m=now.month, d=now.day, y=now.year), PC2M.bot_input_rows(rows))
    input_sha = _sha256(bot_csv)
    out.update(bot_csv=str(bot_csv), bot_csv_sha256=input_sha, loanmod_version=lm_version)
    sources_txt = {k: f"{v}  SHA-256 {out['source_sha256'][k][:16]}..." for k, v in src.items()}
    stop_reason = ""
    if diffs and e.get("require_sheet_python_agree", True):
        stop_reason = f"the sheet and Python disagree ({len(diffs)}): " + "; ".join(diffs[:5])
    elif sanity:
        stop_reason = "whole-list limit: " + "; ".join(sanity)
    if stop_reason:
        status.set(st, "fail", stop_reason[:300])
    else:
        status.set(st, "pass", f"sheet and Python agree on {len(rows)} row(s); {len(q)} qualify (${sm['total']:,.2f})")
        log.ok(f"E2 check: sheet and Python agree on {len(rows)} row(s); {len(q)} qualify (${sm['total']:,.2f})")
    for x in sm["would_post"]:
        log.info(f"   {'POST' if real else 'WOULD POST'} {x}")
    for why, items in sm["skips"].items():
        log.info(f"   {why}: {', '.join(items)}")
    bot_results: dict = {}
    result, detail = "", ""
    bp: list[str] = []
    if q and not stop_reason:      # installed-bot checks (read-only): practice reports them, live refuses on them
        found = locate_bot(ecfg, log, e["bot"], ["Loan Id", "Amount", "Dealer"])
        bp = e2_bot_problems(ecfg, found) + [p for p in found.get("problems") or [] if "NOT confirmed" not in p]
        out["bot_check"] = {"version": found.get("version"), "problems": bp}
    if stop_reason:
        result, detail = "FAIL", f"posted nothing - {stop_reason}"
    elif not q:
        result, detail = "PASS (nothing to post)", f"{len(rows)} candidate(s), 0 qualify - nothing posted"
    elif not real:
        (e2_dir / "WOULD_POST.txt").write_text(PC2M.would_post_text(rows, run_id, "PRACTICE", sources_txt), encoding="utf-8")
        step = {"id": E2_ID, "bot": e["bot"], "name": "PrivateCompany2 Mail-In"}
        run_bot(ecfg, log, status, step, {"csv": bot_csv, "rows": len(q)}, e2_dir, dry_flag=True, practice_reason=why_not)
        result, detail = "PRACTICE", f"WOULD POST {len(q)} loan(s) ${sm['total']:,.2f} ({why_not}) - nothing posted. {e2_dir / 'WOULD_POST.txt'}"
        if bp:
            detail += " | LIVE WOULD BE REFUSED: " + "; ".join(bp)
    else:
        # ---- 4. LIVE: the PrivateCompany2 Loan Mod bot through the chain's runner (headless, PID-only cleanup, its own time limit)
        (e2_dir / "POST_LIST.txt").write_text(PC2M.would_post_text(rows, run_id, "LIVE", sources_txt), encoding="utf-8")
        if bp:
            raise ChainStop("REFUSED - " + "; ".join(bp) + " - nothing posted")
        if prog is not None and prog.done(E2_ID, "bot_started"):
            raise ChainStop(f"E2 already started the PrivateCompany2 Loan Mod today (run {prog.data[E2_ID]['bot_started']['run_id']}) - "
                            f"never re-run automatically; check PrivateCompany2 Payment History first. Nothing posted")
        others = e2_other_loanmod_running(log)
        if others is None or others:
            raise ChainStop("REFUSED - " + ("could not check whether another PrivateCompany2 Loan Mod is running" if others is None
                                            else "another PrivateCompany2 Loan Mod is running: " + ", ".join(others)) + " - nothing posted")
        step = {"id": E2_ID, "bot": e["bot"], "name": "PrivateCompany2 Mail-In"}
        run_bot(ecfg, log, status, step, {"csv": bot_csv, "rows": len(q)}, e2_dir, dry_flag=False,
                on_launch=(lambda: prog.mark(E2_ID, "bot_started", run_id)) if prog is not None else None)
        complete = bot_csv.with_name(bot_csv.stem + (ecfg["bots"][e["bot"]].get("complete_suffix") or "_COMPLETE_LOANMOD.csv"))
        res_rows = PC2M._rows(complete) if complete.is_file() else []
        seen: dict = {}
        for r in res_rows:
            seen.setdefault(PC2M.norm_id(r.get("loan_id")), []).append(r)
        want = [r["loan_id"] for r in q]
        bad = [lid for lid in want if len(seen.get(lid) or []) != 1] + [lid for lid in seen if lid not in want]
        bot_results = {lid: v[0] for lid, v in seen.items() if v}
        posted = [lid for lid in want if str((bot_results.get(lid) or {}).get("status", "")).lower() in PC2M.APPLIED_STATUSES]
        review = [lid for lid in want if str((bot_results.get(lid) or {}).get("status", "")).lower() == "needs_review"]
        others_st = {lid: (bot_results.get(lid) or {}).get("status", "missing") for lid in want if lid not in posted}
        out.update(posted=len(posted), posted_total=round(sum(r["privatecompany2_amount"] for r in q if r["loan_id"] in posted), 2),
                   skipped=len(rows) - len(posted), bot_statuses=others_st, needs_review=review, complete_csv=str(complete))
        if prog is not None:
            prog.mark(E2_ID, "bot_done", run_id)
        if bad or review:
            result = "FAIL"
            detail = (f"posted {len(posted)} of {len(q)}" + (f"; loans not exactly once in the results: {bad}" if bad else "")
                      + (f"; NEEDS REVIEW {review} - check PrivateCompany2 Payment History before anything else; never re-run" if review else ""))
        else:
            result, detail = "PASS", f"posted {len(posted)} of {len(q)} (${out['posted_total']:,.2f}); not posted: {others_st or 'none'}"
    st = status.add(f"{E2_ID}_record", "E2: Ledger + 'PrivateCompany2 Mail-In History' + run record")
    status.set(st, "running")
    lrows = PC2M.ledger_rows(rows, run_id, mode_lbl, now.date(), chain_build, lm_version, input_sha, bot_results)
    PC2M.append_ledger(ledger_path, lrows)
    hist = e2_append_history(ecfg, e, lrows, e2_dir)
    out["history"] = {k: hist.get(k) for k in ("ok", "error", "first_row", "last_row", "appended")}
    rec = {"run_id": run_id, "e2_build": PC2M.VERSION, "chain_build": chain_build, "pc": socket.gethostname(),
           "user": os.environ.get("USERNAME", ""), "mode": mode_lbl, "why_practice": "" if real else why_not,
           "loanmod_version": lm_version, "bot_csv": str(bot_csv), "bot_csv_sha256": input_sha,
           "sources": out["sources"], "source_sha256": out["source_sha256"], "counts": {"privatecompany2": len(privatecompany2), "auth": len(auth),
           "loanids": len(lids), "candidates": len(rows), "qualify": len(q)}, "total": sm["total"], "would_post": sm["would_post"],
           "skips": sm["skips"], "sheet_python_diffs": diffs, "sanity": sanity, "result": result, "detail": detail,
           "changed_in_privatecompany2": [{"loan_id": lid, "amount": b.get("amount"), "status": b.get("status"), "at": b.get("processed_at")}
                                for lid, b in bot_results.items() if str(b.get("status", "")).lower() in PC2M.APPLIED_STATUSES],
           "ledger": str(ledger_path), "history": out["history"], "write": out.get("write")}
    (e2_dir / "run_record.json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    status.set(st, "pass" if hist.get("ok") else "fail", f"ledger +{len(lrows)} row(s); History tab "
               + (f"rows {hist.get('first_row')}..{hist.get('last_row')}" if hist.get("ok") else f"NOT updated: {hist.get('error')}"))
    if not hist.get("ok"):
        log.warn(f"E2 History tab not updated: {hist.get('error')} (the ledger file {ledger_path} has the rows)")
    return {**out, "result": result, "detail": detail, "run_record": str(e2_dir / "run_record.json"), "ledger": str(ledger_path)}


# ----------------------------------------------------------------------------- 2026-12-02 close Test PC2 at the end
# Owner 12/02 ("Yes, close it at the end"): from 12/01 the chain runs on Ops Lead's PC and opens Test PC2 over the share
# (\\HUB-PC\PC2Workbook - the file lives on Owner's PC). It stayed open in Ops Lead's Excel all day, so Owner's PC could
# only open it read-only: the 0 Pay / LIST_ID_A auto-sends and the panel buttons there could not refresh and save it.
# Now, after the last save of a run that PASSED, the chain closes ONLY that workbook, and only when Excel says it is
# Saved (nothing to lose). Unsaved changes -> it stays open and the log says so. Never Quits Excel, never touches other
# workbooks, never changes the run's result. config close_workbook_at_end: "auto" (default) = only when
# workbook_local_path is on another PC (a \\server\share path - Ops Lead's PC); "never"; "always". On Owner's PC (C:\ path)
# nothing changes: the workbook is left open as before.
CLOSE_BOOK_TIMEOUT_S = 60


def close_workbook_wanted(cfg: dict) -> bool:
    mode = str(cfg.get("close_workbook_at_end") or "auto").strip().lower()
    if mode in ("never", "off", "false", "no"):
        return False
    if mode in ("always", "on", "true", "yes"):
        return True
    return str(cfg.get("workbook_local_path") or "").startswith("\\\\")


def _close_book_if_saved(name: str) -> dict:
    """Find THE workbook in whichever Excel holds it (Running Object Table - binding never opens a file) and close it
    without saving, but only if it is Saved."""
    if pythoncom is None:
        return {"outcome": "problem", "reason": "pywin32 is not available on this PC"}
    pythoncom.CoInitialize()
    try:
        rot = pythoncom.GetRunningObjectTable()
        ctx = pythoncom.CreateBindCtx(0)
        want = name.lower()
        for mk in rot:
            try:
                dn = str(mk.GetDisplayName(ctx, None) or "")
            except pythoncom.com_error:
                continue
            low = dn.replace("/", "\\").lower()
            if not (low == want or low.endswith("\\" + want)):
                continue
            wb = win32com.client.Dispatch(rot.GetObject(mk).QueryInterface(pythoncom.IID_IDispatch))
            if not wb.Saved:
                return {"outcome": "unsaved", "reason": "the workbook has unsaved changes", "where": dn}
            wb.Close(False)
            return {"outcome": "closed", "where": dn}
        return {"outcome": "not_open"}
    except Exception as exc:  # noqa: BLE001 - pywintypes.com_error and friends
        return {"outcome": "problem", "reason": f"Excel did not let go ({type(exc).__name__}: {exc})"[:300]}
    finally:
        pythoncom.CoUninitialize()


def workbook_report_tail(data: dict) -> str:
    """End of the report's 'Workbook: saved ...' line: closed at the end (Ops Lead's run) or left open (as before)."""
    wc = data.get("workbook_closed") or {}
    if wc.get("outcome") == "closed":
        return f"; closed at {str(wc.get('at'))[11:19]} (the file lives on another PC)"
    tail = "; left open"
    if wc.get("outcome") in ("unsaved", "problem"):
        tail += f" (could not close it: {wc.get('reason')})"
    return tail


def close_workbook_at_end(cfg: dict, log: "ChainLog", status: "ChainStatus", closer=None,
                          timeout: float = CLOSE_BOOK_TIMEOUT_S) -> dict | None:
    """None = not wanted on this PC. Else {outcome: closed / not_open / unsaved / problem, ...}, also in
    status.data['workbook_closed']. A hung Excel never hangs the chain (own thread, time limit)."""
    if not close_workbook_wanted(cfg):
        return None
    name = str(cfg.get("workbook_name") or "")
    fn = closer or _close_book_if_saved
    box: dict = {}
    th = threading.Thread(target=lambda: box.setdefault("r", fn(name)), name="pc2-closebook", daemon=True)
    th.start()
    th.join(timeout)
    res = dict(box.get("r") or {"outcome": "problem",
                                "reason": f"Excel did not answer within {int(timeout)} s (busy or hung)"})
    res["at"] = datetime.now().isoformat(timespec="seconds")
    try:
        status.data["workbook_closed"] = res
        status.save()
    except Exception:  # noqa: BLE001
        pass
    o = res.get("outcome")
    if o == "closed":
        log.ok("Test PC2 CLOSED in this PC's Excel at the end (it was saved; the file lives on another PC, so that PC "
               "can refresh and save it now)")
    elif o == "not_open":
        log.info("Test PC2 was not open in this PC's Excel at the end - nothing to close")
    elif o == "unsaved":
        log.warn("Test PC2 has UNSAVED changes at the end - LEFT OPEN on purpose (nothing discarded). Other PCs can only "
                 "open it read-only until it is closed.")
    else:
        log.warn(f"Test PC2 could not be closed at the end ({res.get('reason')}) - left open. Other PCs can only open "
                 "it read-only until it is closed.")
    return res


def e2_save_fallback(ecfg: dict, log: "ChainLog", status: "ChainStatus", run_dir: Path) -> None:
    """E2 wrote into the workbook: save ONCE now (final_save_once.ps1: safety copy + Save, never Quits)."""
    x = status.data.get("e2") or {}
    if not x.get("wrote_workbook"):
        return
    st = status.add(f"{E2_ID}_save", "E2: Save the workbook once")
    status.set(st, "running")
    try:
        d = Path(run_dir) / E2_ID
        d.mkdir(parents=True, exist_ok=True)
        sv = save_workbook_once(ecfg, save_cfg(ecfg), d)
    except Exception as exc:  # noqa: BLE001
        sv = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    x["save"] = sv
    status.set(st, "pass" if sv.get("ok") else "fail", "saved" if sv.get("ok") else str(sv.get("error")), saved_at=_now() if sv.get("ok") else None)
    (log.ok if sv.get("ok") else log.warn)(f"E2 save of Test PC2: {'ok' if sv.get('ok') else 'FAILED ' + str(sv.get('error'))}")
    status.save()


def e2_report_lines(data: dict) -> list[str]:
    x = data.get("e2")
    if not x or not x.get("enabled"):
        return []
    out = ["", f"E2: PrivateCompany2 Mail-In (Auth Cron -> PrivateCompany2 Loan Mod; never changes the crons' result) - mode {x.get('mode')}: {x.get('result')}"
               + (f"  {_hms(x['seconds'])}" if x.get("seconds") is not None else "")]
    if x.get("detail"):
        out.append(f"  {x['detail']}")
    if x.get("candidates") is not None:
        out.append(f"  Candidates (Auth Cron processed): {x.get('candidates')}   Qualify: {x.get('qualify', 0)}   Total ${float(x.get('total') or 0):,.2f}")
    for w in x.get("would_post") or []:
        out.append(f"  {'POSTED/SENT' if x.get('live') else 'WOULD POST'}: {w}")
    for why, items in (x.get("skips") or {}).items():
        out.append(f"  {why}: {', '.join(items)}")
    for d in x.get("sheet_python_diffs") or []:
        out.append(f"  SHEET vs PYTHON: {d}")
    for r in x.get("refusals") or []:
        out.append(f"  REFUSED: {r}")
    if x.get("posted") is not None:
        out.append(f"  PrivateCompany2 Loan Mod: posted {x.get('posted')} (${float(x.get('posted_total') or 0):,.2f}); not posted {json.dumps(x.get('bot_statuses') or {})}")
    if x.get("needs_review"):
        out.append(f"  NEEDS REVIEW {x['needs_review']}: check PrivateCompany2 Payment History before anything else; never re-run")
    w = x.get("write") or {}
    if w:
        out.append(f"  Sheet   : {'ok' if w.get('ok') else 'FAIL ' + str(w.get('error'))[:200]}; safety copy {w.get('safety_copy') or '-'}")
    h = x.get("history") or {}
    if h:
        out.append(f"  History : {'rows ' + str(h.get('first_row')) + '..' + str(h.get('last_row')) if h.get('ok') else 'NOT updated ' + str(h.get('error'))[:200]}")
    if x.get("save"):
        out.append(f"  Save    : {'ok' if x['save'].get('ok') else 'FAIL ' + str(x['save'].get('error'))}")
    if x.get("bot_csv"):
        out.append(f"  Files   : {x['bot_csv']} (SHA-256 {str(x.get('bot_csv_sha256'))[:12]}...); {x.get('run_record', '')}")
    for i in x.get("incomplete") or []:
        out.append(f"  INCOMPLETE Loan Mod run: {i.get('text')}")
    return out


# ----------------------------------------------------------------------------- main flows
def run_ita(cfg: dict, log: ChainLog, status: ChainStatus, step: dict, run_dir: Path, args) -> None:
    """Inception Transaction Auth update (ita_update.py). TEST MODE unless config ita.real_write=true and no --dry-run.
    Real mode = delete/paste/FillDown Q, verify, CalculateFull, fit 'Auth Inhouse Cron', safety copy + ONE Save."""
    ita = cfg.get("ita") or {}
    st = status.add(f"{step['id']}_ita", "Inception Trans Auth update")
    if not ita.get("enabled", True):
        log.info("Inception Trans Auth update is disabled in config (ita.enabled=false) - skipped")
        status.set(st, "skipped", "disabled in config")
        return
    real_req = not args.dry_run
    will_write = real_req and bool(ita.get("real_write"))
    log.info(f"Inception Trans Auth update: {'REAL WRITE' if will_write else 'TEST MODE (read-only)'}"
             + ("" if will_write else ("  (--dry-run)" if args.dry_run else "  (config ita.real_write=false)")))
    status.set(st, "running")
    res_path = run_dir / "ita_result.json"
    cmd = [sys.executable, str(ROOT / "ita_update.py"), "--log", str(log.path), "--result", str(res_path),
           "--run-dir", str(run_dir)]
    if real_req:
        cmd.append("--real")
    if args.ita_from:
        cmd += ["--ita-from", args.ita_from]
    if args.override_lock:
        cmd.append("--override-lock")
    limit = int(ita.get("timeout_minutes", 90)) * 60
    with (run_dir / "ita_stdout.txt").open("w", encoding="utf-8") as out:
        proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            status.set(st, "fail", f"still running after {_hms(limit)} (left running, not killed)")
            raise ChainStop(f"Inception Trans Auth update did not finish within {_hms(limit)} - chain stopped")
    try:
        res = json.loads(res_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        res = {"ok": False, "error": f"no result file (exit {proc.returncode}) - see {run_dir / 'ita_stdout.txt'}"}
    if not res.get("ok"):
        status.set(st, "fail", str(res.get("error"))[:300], ita=res)
        raise ChainStop(f"Inception Trans Auth update failed - chain stopped (Auth Inhouse Cron NOT exported): {res.get('error')}")
    detail = (f"delete {res.get('delete_count', 0):,} / paste {res.get('paste_count', 0):,} rows (cutoff {res.get('cutoff')})"
              f" -> last row {res.get('new_last_row', 0):,}")
    if res.get("mode") == "REAL":
        status.set(st, "pass", detail + " - written, verified, saved", ita=res)
        log.ok(f"Inception Trans Auth update done: {detail}")
    else:
        status.set(st, "test", "would " + detail, ita=res)
        log.dry(f"Inception Trans Auth update TEST done (nothing written): would {detail}")


# ----------------------------------------------------------------------------- on-demand dialers (2026-10-15)
CONFIRM_REQ = STATE_DIR / "dialer_confirm_request.json"   # chain -> panel: "please confirm these counts"
CONFIRM_RESP = STATE_DIR / "dialer_confirm.json"          # panel -> chain: {"run_id": ..., "decision": "confirm"|"cancel"}
CONFIRM_TIMEOUT_MIN = 30


def dialer_cfg(cfg: dict, dialer_id: str) -> dict:
    d = (cfg.get("dialers") or {}).get(dialer_id)
    if not isinstance(d, dict):
        raise ChainStop(f"dialer '{dialer_id}' is not in config.json 'dialers'")
    return d


def dialer_lock_path(dialer_id: str, day: datetime | None = None) -> Path:
    """state\\dialer_uploaded_<id>_YYYYMMDD.json - the once-per-calendar-day (machine time = CT) upload lock."""
    return STATE_DIR / f"dialer_uploaded_{dialer_id}_{(day or datetime.now()):%Y%m%d}.json"


def dialer_lock_read(dialer_id: str, day: datetime | None = None) -> dict | None:
    p = dialer_lock_path(dialer_id, day)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"uploaded_at": None}
    except Exception:  # noqa: BLE001
        return {"uploaded_at": None, "unreadable": True}   # a lock file that exists always locks


def dialer_is_live(cfg: dict, d: dict) -> bool:
    """A LIVE upload needs all three switches. Today none is on and no live upload exists."""
    return bool(d.get("privatecompany7_upload_enabled")) and bool(d.get("real_start")) and bool(cfg.get("real_start"))


def dialer_assert_can_go_live(d: dict) -> None:
    """Refuses a live upload when this dialer was already uploaded today (the PrivateCompany7 upload ADDS to the list)."""
    lock = dialer_lock_read(d["id"])
    if lock is not None:
        at = str(lock.get("uploaded_at") or "")[11:16] or "earlier"
        raise ChainStop(f"{d['label']} was already uploaded today at {at} ({lock.get('rows', '?')} rows). "
                        f"The upload ADDS to PrivateCompany7 list {d.get('privatecompany7_list_id')}, so it is allowed once per day. Nothing was uploaded.")


def record_dialer_upload_success(cfg: dict, d: dict, log: "ChainLog", *, rows_uploaded: int, rows_expected: int,
                                 csv_path, run_id: str, confirmed: bool) -> bool:
    """THE hook a future real PrivateCompany7 upload must call, and ONLY after PrivateCompany7 confirmed every row was added.
    Writes the once-a-day lock. Never writes it for: practice runs, unconfirmed/failed/partial uploads, or a second upload today."""
    why = None
    if not dialer_is_live(cfg, d):
        why = "this was a practice run (a live upload needs privatecompany7_upload_enabled + dialer real_start + config real_start)"
    elif not confirmed:
        why = "the upload was not confirmed successful"
    elif rows_expected <= 0 or rows_uploaded != rows_expected:
        why = f"partial or empty upload ({rows_uploaded} of {rows_expected} rows)"
    elif dialer_lock_read(d["id"]) is not None:
        why = "a lock already exists for today"
    if why:
        log.warn(f"Upload lock NOT written: {why}")
        return False
    p = dialer_lock_path(d["id"])
    STATE_DIR.mkdir(exist_ok=True)
    data = {"dialer_id": d["id"], "label": d["label"], "date": f"{datetime.now():%Y-%m-%d}", "uploaded_at": _now(),
            "rows": int(rows_uploaded), "privatecompany7_list_id": d.get("privatecompany7_list_id"), "privatecompany7_list_name": d.get("privatecompany7_list_name"),
            "file": str(csv_path), "run_id": run_id, "upload_mode": d.get("upload_mode")}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    log.ok(f"Upload lock written for today: {p.name} ({rows_uploaded:,} rows). {d['label']} is locked until tomorrow.")
    return True


def _clear_confirm_files() -> None:
    for f in (CONFIRM_REQ, CONFIRM_RESP):
        try:
            f.unlink()
        except OSError:
            pass


def dialer_review(d: dict, export: dict, log: "ChainLog", status: "ChainStatus") -> dict:
    """Counts, rejects and NF rows for the live feed + the confirmation card. Reads only the CSVs just written."""
    dc = d.get("dialer_checks") or {}
    rows, rej = int(export["rows"]), int(export["rejected"])
    csv_path = Path(export["csv"])
    nf_rows, bad_phone, other, dup_removed, canceled, labeled = [], 0, 0, 0, 0, 0
    if rej:
        rp = csv_path.with_name(csv_path.stem + "_REJECTED.csv")
        try:
            with rp.open(newline="", encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    why = str(r.get("Reject Reason", ""))
                    ident = str(r.get(dc.get("id_header", ""), "")).strip() or next(
                        (v for k, v in r.items() if k != "Reject Reason" and str(v).strip() and str(v).strip().upper() != "NF"), "?")
                    if why.startswith("NF:"):
                        nf_rows.append(f"{ident} (sheet row {r['Sheet Row']})" if r.get("Sheet Row") else ident)
                    elif why.startswith("bad phone"):
                        bad_phone += 1
                    elif why.startswith("duplicate phone"):
                        dup_removed += 1
                    elif why.startswith("canceled contract"):
                        canceled += 1
                    elif why.startswith("labeled:"):
                        labeled += 1
                    else:
                        other += 1
        except OSError as exc:
            log.warn(f"could not read {rp.name}: {exc}")
    # 2026-10-20: repeats were already removed by apply_row_checks; re-check the written file (must be 0)
    ph_cols = dialer_phone_cols(d) or [dc.get("phone_header", "phone")]
    try:
        with csv_path.open(newline="", encoding="utf-8-sig") as fh:
            left = PD.find_duplicate_phones(list(csv.DictReader(fh)), ph_cols)
    except OSError as exc:
        raise ChainStop(f"could not re-read {csv_path.name} to check for repeated phone numbers: {exc}") from exc
    dups = sum(k - 1 for k in left.values())
    lid, lname = d.get("privatecompany7_list_id"), d.get("privatecompany7_list_name")
    log.info(f"{d['label']} -> PrivateCompany7 list {lid} ({lname}): {rows:,} row(s) ready, {rej:,} rejected "
             f"(NF {len(nf_rows)}, bad phone {bad_phone}, other {other}" + (f", canceled {canceled}" if canceled else "")
             + (f", paying elsewhere {labeled}" if labeled else "") + f"), {dup_removed:,} duplicate phone row(s) removed, "
             f"{dups:,} repeated phone number(s) left" + ("" if PD.PHONE_DEDUPE_ENABLED else " (phone dedupe OFF - raw rows, Ops Agent dedupes)"))
    if dups and PD.PHONE_DEDUPE_ENABLED:   # 2026-11-10: repeats are allowed while the dedupe is off
        raise ChainStop(f"{d['label']}: {csv_path.name} still has {len(left)} repeated phone number(s) - refusing. Nothing was uploaded.")
    idname = dc.get("id_header") or "id"
    for ident in nf_rows[:25]:
        log.warn(f"NF row left out: {idname} {ident} - contact info not found in the lookup (see {csv_path.stem}_REJECTED.csv)")
    if len(nf_rows) > 25:
        log.warn(f"... and {len(nf_rows) - 25} more NF row(s)")
    if not nf_rows:
        log.ok("No NF rows")
    for s in status.data["steps"]:
        if s["id"] == f"{d['id']}_export":
            s.update(nf=len(nf_rows), bad_phone=bad_phone, dup_phones=dups, dup_removed=dup_removed, canceled=canceled, labeled=labeled)
    status.save()
    return {"rows": rows, "rejected": rej, "nf": len(nf_rows), "nf_ids": nf_rows[:25], "bad_phone": bad_phone,
            "other": other, "dups": dups, "dup_removed": dup_removed, "canceled": canceled,
            "labeled": labeled}


def dialer_confirm(d: dict, log: "ChainLog", status: "ChainStatus", run_id: str, info: dict, csv_path: Path,
                   timeout_s: float | None = None, poll_s: float = 2.0) -> bool:
    """Waits for the panel's confirmation card (counts shown there). Stop flag = hard stop; no answer in 30 min = cancel."""
    st = status.add(f"{d['id']}_confirm", f"Your OK: {info['rows']:,} rows for PrivateCompany7 list {d['privatecompany7_list_id']}?")
    status.set(st, "running", "waiting for your OK in the panel")
    _clear_confirm_files()
    req = {"run_id": run_id, "dialer_id": d["id"], "label": d["label"], "list_id": d.get("privatecompany7_list_id"),
           "list_name": d.get("privatecompany7_list_name"), "csv": str(csv_path), "practice": True, "at": _now(), **info}
    STATE_DIR.mkdir(exist_ok=True)
    CONFIRM_REQ.write_text(json.dumps(req, indent=2), encoding="utf-8")
    limit = (CONFIRM_TIMEOUT_MIN * 60) if timeout_s is None else timeout_s
    log.info(f"Waiting for your OK in the panel: {info['rows']:,} rows, {info['rejected']:,} rejected, NF {info['nf']} "
             f"(no answer in {CONFIRM_TIMEOUT_MIN} min = cancelled)")
    t0 = time.time()
    decision, why = "cancel", "timed out"
    try:
        while True:
            if STOP_FLAG.exists():
                status.set(st, "fail", "stopped from the panel")
                raise ChainStop("Stopped from the panel while waiting for your OK. Nothing was uploaded.")
            try:
                resp = json.loads(CONFIRM_RESP.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                resp = {}
            if resp.get("run_id") == run_id and resp.get("decision") in ("confirm", "cancel"):
                decision, why = resp["decision"], "answered in the panel"
                break
            if time.time() - t0 > limit:
                break
            time.sleep(poll_s)
    finally:
        _clear_confirm_files()
    if decision == "confirm":
        status.set(st, "pass", "confirmed in the panel (practice - nothing is uploaded)")
        log.ok(f"Confirmed in the panel after {_hms(time.time() - t0)}")
        return True
    status.set(st, "skipped", f"cancelled ({why})")
    log.warn(f"CANCELLED ({why}) - nothing was uploaded")
    return False


def dialer_final_phone_gate(d: dict, csv_path: Path) -> int:
    """Final assert right before the PrivateCompany7 upload (2026-10-20): re-reads the exact file that would be uploaded and refuses
    (ChainStop) if it is missing or any phone number appears twice. Returns the row count."""
    p = Path(csv_path)
    if not p.is_file():
        raise ChainStop(f"{d.get('label')}: upload file not found ({p}). Nothing was uploaded.")
    with p.open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        rows = list(rd)
        heads = list(rd.fieldnames or [])
    cols = dialer_phone_cols(d) or PD.phone_columns(heads)
    try:
        PD.assert_no_duplicate_phones(rows, cols, f"{d.get('label')} upload file {p.name}")
    except PD.DuplicatePhoneError as exc:
        raise ChainStop(f"{exc} Nothing was uploaded.") from exc
    return len(rows)


def dialer_upload_stub(cfg: dict, d: dict, log: "ChainLog", status: "ChainStatus", rows: int, csv_path: Path) -> None:
    """The PrivateCompany7 upload does NOT exist yet. This only logs what it would do. privatecompany7_upload_enabled=true is refused."""
    lid, lname = d.get("privatecompany7_list_id"), d.get("privatecompany7_list_name")
    st = status.add(f"{d['id']}_upload", f"Upload to PrivateCompany7 list {lid} ({lname})")
    status.set(st, "running")
    mode = d.get("upload_mode") or "add"
    if d.get("privatecompany7_upload_enabled"):
        dialer_assert_can_go_live(d)   # already uploaded today -> refuse with that reason first
        status.set(st, "fail", "privatecompany7_upload_enabled is true but the real PrivateCompany7 upload is not built")
        raise ChainStop("privatecompany7_upload_enabled is true for this dialer, but the real PrivateCompany7 upload is NOT built - "
                        "nothing was uploaded. Set it back to false in config.json.")
    why = ['privatecompany7_upload_enabled false', 'upload not built']
    if not cfg.get("real_start"):
        why.append('config "real_start": false')
    if not d.get("real_start"):
        why.append(f'dialers.{d["id"]}.real_start false')
    try:
        dialer_final_phone_gate(d, csv_path)   # 2026-10-20: never the same number twice - checked on the exact file
    except ChainStop as exc:
        status.set(st, "fail", str(exc))
        raise
    if PD.PHONE_DEDUPE_ENABLED:
        log.ok(f"Phone check passed: no number appears twice in {Path(csv_path).name}")
    else:
        log.info(f"Phone dedupe OFF (Owner 2026-11-10): {Path(csv_path).name} is sent with raw rows - repeated numbers kept")
    log.dry(f"WOULD UPLOAD {rows:,} rows to PrivateCompany7 list {lid} ({lname})  [upload_mode={mode}; {', '.join(why)}]")
    log.dry(f"   file = {csv_path}")
    status.set(st, "dry", f"WOULD UPLOAD {rows:,} rows to list {lid} ({lname}) - nothing uploaded",
               rows=rows, list_id=lid, upload_mode=mode)


def dialer_email_cfg(cfg: dict) -> dict:
    return dict(cfg.get("dialer_email") or {})


def dialer_email_recipients(ec: dict) -> tuple[list[str], list[str], list[str]]:
    """(to, cc, dropped non-company). test_only_to -> that one address, no cc."""
    def clean(xs):
        return [str(a).strip() for a in (xs or []) if str(a).strip()]
    test = str(ec.get("test_only_to") or "").strip()
    to, cc = ([test], []) if test else (clean(ec.get("to")), clean(ec.get("cc")))
    if not test:   # 2026-11-10 panel Add / Remove (dialer_email.extra_to / extra_cc / removed)
        to, cc = _dialer_recipients_merge(to, cc, ec)
    bad = [a for a in to + cc if not a.lower().endswith(COMPANY_EMAIL_DOMAIN)]
    to = [a for a in to if a not in bad]
    cc = [a for a in cc if a not in bad and a.lower() not in {t.lower() for t in to}]
    if not test:   # 2026-11-10 panel tick boxes: dialer_email.recipients_off (unticked people) get nothing
        to, cc, _off = _dialer_recipients_off(to, cc, ec.get("recipients_off"))
    return to, cc, bad


# 2026-11-19 Owner: the dialer list emails are "nice and sweet": one header line + a pivot of the rows by Finance Company
# (same look as the Dialer Call Audit snapshot email: navy bar, light grey lines). Finance Company is column M of the dialer tab; it is
# dropped from the CSV (dialer_checks.drop_columns) so the counts come from <file>_raw.csv minus <file>_REJECTED.csv = the rows sent.
DIALER_FIN_HEADER = "Finance Company"


def _fin_counts_of(path: Path) -> dict | None:
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        if DIALER_FIN_HEADER not in (rd.fieldnames or []):
            return None
        out: dict = {}
        for r in rd:
            k = str(r.get(DIALER_FIN_HEADER, "")).strip() or "(blank)"
            out[k] = out.get(k, 0) + 1
    return out


# 2026-11-25 (Owner): email pivot rows in a fixed order, same as the snapshot - PrivateCompany4 LAST, (blank) after.
DIALER_FIN_ORDER = ["Store 3", "Store 2", "Store 1", "CHECK", "PrivateCompany3", "PrivateCompany4"]


def dialer_fin_sort_key(kv: tuple[str, int]) -> tuple:
    """Sort key for (label, count): Store 3, Store 2, Store 1, CHECK, PrivateCompany3, PrivateCompany4 (the '0 Pay ' / '1+ ' prefix is
    ignored), then any other label biggest first, then (blank)."""
    label = str(kv[0])
    if label == "(blank)":
        return (2, 0, 0, label)
    short = label
    for pre in ("0 Pay ", "1+ "):
        if short.startswith(pre):
            short = short[len(pre):]
            break
    short = short.strip().lower()
    for i, name in enumerate(DIALER_FIN_ORDER):
        if short == name.lower():
            return (0, i, 0, label)
    return (1, 0, -kv[1], label)


def dialer_fin_counts(csv_path: Path) -> list[tuple[str, int]] | None:
    """Rows per Finance Company in the file that is actually sent, in DIALER_FIN_ORDER (PrivateCompany4 last, then others
    biggest first, (blank) last). None = no Finance Company data."""
    csv_path = Path(csv_path)
    counts = _fin_counts_of(csv_path)
    if counts is None:
        raw = csv_path.with_name(csv_path.stem + "_raw.csv")
        if not raw.exists():
            return None
        allc = _fin_counts_of(raw)
        if allc is None:
            return None
        rej = csv_path.with_name(csv_path.stem + "_REJECTED.csv")
        left = (_fin_counts_of(rej) or {}) if rej.exists() else {}
        counts = {k: v - left.get(k, 0) for k, v in allc.items() if v - left.get(k, 0) > 0}
    return sorted(counts.items(), key=dialer_fin_sort_key)


def dialer_fin_counts_checked(csv_path: Path, rows: int, log=None) -> list[tuple[str, int]] | None:
    """dialer_fin_counts, but only when it adds up to the rows being sent; any problem -> None (the email goes without the table)."""
    try:
        counts = dialer_fin_counts(csv_path)
        if counts and sum(n for _k, n in counts) != rows:
            if log:
                log.warn(f"Finance Company pivot left out: its counts ({sum(n for _k, n in counts):,}) do not match the {rows:,} rows sent")
            return None
        return counts or None
    except Exception as exc:  # noqa: BLE001
        if log:
            log.warn(f"Finance Company pivot left out ({type(exc).__name__}: {exc})")
        return None


def _dialer_pivot_cells(counts: list[tuple[str, int]]) -> list[tuple[str, str, str]]:
    total = sum(n for _k, n in counts) or 1
    cells = [(k, f"{n:,}", f"{100.0 * n / total:.1f}%") for k, n in counts]
    return cells + [("Total", f"{sum(n for _k, n in counts):,}", "100.0%")]


def _dialer_footer(info: dict, csv_path: Path) -> str:
    left = int((info or {}).get("rejected") or 0)
    return f"Attached: {Path(csv_path).name}" + (f"  -  {left:,} left out of the file" if left else "")


def dialer_email_text(d: dict, info: dict, csv_path: Path, rows: int, now: datetime, refreshed: bool = True,
                      counts: list[tuple[str, int]] | None = None) -> tuple[str, str]:
    """(subject, plain-text part). The subject is unchanged; the body is one header line + the Finance Company pivot."""
    subject = f"{d['label']} {now:%m/%d/%Y} - {rows:,} rows"
    lines = [f"{d['label']} - {now:%m/%d/%Y} - {rows:,} rows", ""]
    if counts:
        cells = _dialer_pivot_cells(counts)
        w = max(len(c[0]) for c in cells + [(DIALER_FIN_HEADER, "", "")])
        wn = max(len(c[1]) for c in cells + [("", "Rows", "")])
        lines.append(f"{DIALER_FIN_HEADER.ljust(w)}  {'Rows'.rjust(wn)}  {'%':>6}")
        lines.append("-" * (w + wn + 10))
        for i, (k, n, p) in enumerate(cells):
            if i == len(cells) - 1:
                lines.append("-" * (w + wn + 10))
            lines.append(f"{k.ljust(w)}  {n.rjust(wn)}  {p:>6}")
        lines.append("")
    lines.append(_dialer_footer(info, csv_path))
    return subject, "\n".join(lines)


def dialer_email_html(d: dict, info: dict, csv_path: Path, rows: int, now: datetime,
                      counts: list[tuple[str, int]] | None = None) -> str:
    """HTML part: navy header bar (dialer, date, rows) + Finance Company pivot (cream / white rows, light grey lines, Total row)."""
    import html as H
    navy, line, cream, ink, muted = "#1B365D", "#D4D0C8", "#F0EBE3", "#1A2332", "#8B93A0"
    th = (f'style="background:{navy};color:#fff;padding:7px 12px;font-size:13px;font-weight:600;border:1px solid {navy};'
          'text-align:{a}"')
    table = ""
    if counts:
        cells = _dialer_pivot_cells(counts)
        body = []
        for i, (k, n, p) in enumerate(cells):
            tot = i == len(cells) - 1
            st = (f'padding:7px 12px;font-size:14px;border-bottom:1px solid {line};background:{"#FFFFFF" if tot else (cream if i % 2 == 0 else "#FFFFFF")};'
                  + (f"font-weight:bold;border-top:2px solid {navy};" if tot else "") + "text-align:{a}")
            body.append(f'<tr><td style="{st.format(a="left")}">{H.escape(k)}</td><td style="{st.format(a="right")}">{n}</td>'
                        f'<td style="{st.format(a="right")};color:{"" if tot else muted}">{p}</td></tr>')
        table = (f'<table style="border-collapse:collapse;width:100%;margin:0">'
                 f'<tr><th {th.format(a="left")}>{DIALER_FIN_HEADER}</th><th {th.format(a="right")}>Rows</th>'
                 f'<th {th.format(a="right")}>%</th></tr>' + "".join(body) + "</table>")
    return (f'<html><body style="font-family:Segoe UI,Arial,sans-serif;color:{ink};max-width:520px;margin:0;padding:0">'
            f'<div style="background:{navy};color:#fff;padding:14px 16px;font-size:16px;font-weight:600">'
            f'{H.escape(d["label"])} <span style="font-weight:400;color:#D7E0EA">&nbsp;&middot;&nbsp; {now:%m/%d/%Y} &nbsp;&middot;&nbsp; {rows:,} rows</span></div>'
            f'<div style="padding:12px 0 0 0">{table}</div>'
            f'<p style="font-size:12px;color:{muted};margin:10px 0 0 0">{H.escape(_dialer_footer(info, csv_path))}</p>'
            f'</body></html>')


def dialer_email_send(cfg: dict, d: dict, log: "ChainLog", status: "ChainStatus", info: dict, csv_path: Path,
                      run_id: str, now: datetime | None = None, refreshed: bool = True) -> dict:
    """After your OK: email the exported CSV. Raises ChainStop when nothing could be sent (the run then FAILs)."""
    now = now or datetime.now()
    ec = dialer_email_cfg(cfg)
    to, cc, bad = dialer_email_recipients(ec)
    st = status.add(f"{d['id']}_email", f"Email {d['label']} CSV" + (f" to {', '.join(to)}" if to else ""))
    status.set(st, "running")
    if not ec.get("enabled"):
        status.set(st, "skipped", "dialer_email.enabled is false - nothing was emailed")
        log.warn(f"{d['label']}: dialer_email.enabled is false - nothing was emailed")
        return {"status": "off"}
    if bad:
        log.warn(f"{d['label']} email: dropped non-company recipient(s) {bad}")
    if not to:
        status.set(st, "fail", "nobody is left on the dialer email list - nothing was emailed")
        raise ChainStop("nobody is left on the dialer email list (everyone unticked or removed in the panel, More > Dialers) - nothing was emailed")
    try:
        dialer_final_phone_gate(d, csv_path)   # never the same number twice - checked on the exact file being sent
    except ChainStop as exc:
        status.set(st, "fail", str(exc))
        raise
    rows, _head = csv_data_rows(csv_path)
    want = int(info.get("rows") or 0)
    if rows <= 0:
        status.set(st, "fail", f"{Path(csv_path).name} has 0 data rows - nothing was emailed")
        raise ChainStop(f"{Path(csv_path).name} has 0 data rows - nothing was emailed")
    if rows != want:
        status.set(st, "fail", f"file has {rows:,} rows but the export check counted {want:,}")
        raise ChainStop(f"{Path(csv_path).name} has {rows:,} rows but the export check counted {want:,} - nothing was emailed")
    counts = dialer_fin_counts_checked(csv_path, rows, log)   # 2026-11-19 pivot by Finance Company (None = header + attachment line only)
    subject, body = dialer_email_text(d, info, csv_path, rows, now, refreshed, counts=counts)
    html_body = dialer_email_html(d, info, csv_path, rows, now, counts=counts)
    prof = {"notify": dict((cfg.get("main_chain") or {}).get("notify") or {})}
    rec = {"run_id": run_id, "dialer_id": d["id"], "to": to, "cc": cc, "subject": subject, "attachment": Path(csv_path).name,
           "attachment_path": str(csv_path), "sha256": _sha256(Path(csv_path)), "rows": rows,
           "finance_company_counts": dict(counts) if counts else None,
           "test_only": bool(ec.get("test_only_to")), "sent_at": now.isoformat(timespec="seconds"),
           "sent_by_pc": socket.gethostname()}
    # 2026-12-02 (Owner, plan item 1): the shared sent-today record. One sender at a time across both PCs, and a last look
    # (shared record + this PC's receipts) right before SMTP - on 12/02 the 0 Pay list went out from both PCs at 9:20.
    sdir = shared_dir_for(cfg)
    try:
        with SS.send_lock(sdir, d["id"], now, run_id):
            local = []
            for p in sorted(STATE_DIR.glob(f"dialer_email_{d['id']}_{now:%Y%m%d}_*.json")):
                try:
                    local.append(json.loads(p.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    local.append({"unreadable": True, "_path": str(p)})
            SS.check_not_sent(sdir, d["id"], now, local)
            try:
                rec.update(_smtp_deliver(cfg, prof, to, subject, body, Path(csv_path), cc=cc, html=html_body))
            except Exception as exc:  # noqa: BLE001
                status.set(st, "fail", f"email send failed: {type(exc).__name__}: {str(exc)[:160]}")
                raise ChainStop(f"{d['label']} email send failed: {type(exc).__name__}: {str(exc)[:200]} - the CSV is still at {csv_path}")
            try:
                STATE_DIR.mkdir(exist_ok=True)
                (STATE_DIR / f"dialer_email_{d['id']}_{run_id}.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
            except OSError:
                pass
            if SS.record(sdir, d["id"], rec, run_id) is None and SS.counts_as_sent(rec):
                log.warn(f"{d['label']} email: could not copy the receipt into the shared sent-today record (the other PC may not see it)")
    except (SS.AlreadySent, SS.SendBlocked) as exc:
        status.set(st, "skipped" if isinstance(exc, SS.AlreadySent) else "fail", str(exc))
        raise ChainStop(f"{d['label']}: {exc}. The CSV is still at {csv_path}")
    if not rec.get("accepted"):
        status.set(st, "fail", f"the server refused every recipient {rec.get('refused')}")
        raise ChainStop(f"{d['label']} email: the server refused every recipient {rec.get('refused')}")
    who = ", ".join(rec["accepted"])
    log.ok(f"{d['label']} EMAILED {rows:,} rows ({Path(csv_path).name}) to {who}" + ("  [TEST - test_only_to]" if rec["test_only"] else ""))
    status.set(st, "pass", f"Emailed {rows:,} rows to {who}" + (" (test)" if rec["test_only"] else ""),
               rows=rows, accepted=rec["accepted"], refused=rec.get("refused"))
    return rec


def run_dialer_flow(cfg: dict, log: "ChainLog", status: "ChainStatus", d: dict, args, run_dir: Path, run_id: str) -> str:
    """Panel dialer button: refresh (ticked by default in the panel; untick = book as it is) -> export + checks -> your OK -> email.
    2026-11-02 Owner: 'they should always include a refresh' + 'i should be forced to untick it if i just want it sent from the
    workbook as is' -> the panel's Refresh box now starts TICKED; this follows --refresh exactly as before."""
    did, label = d["id"], d["label"]
    plan = [(f"{did}_refresh", f"Refresh Test PC2 before {label}"),
            (f"{did}_export", f"Export '{d['sheet']}' to CSV + row checks"),
            (f"{did}_confirm", "Your OK: counts before the email"),
            (f"{did}_email", f"Email the {label} CSV")]
    status.set_plan(plan)
    log.step(f"{label}: refresh -> export + checks -> your OK -> email")
    check_controls(log, status, f"before {label} refresh")
    if getattr(args, "refresh", False):
        run_refresh_resilient(cfg, log, status, f"{did}_refresh", f"Refresh Test PC2 before {label}", False, allow_resume=False)
    else:
        st = status.add(f"{did}_refresh", f"Refresh Test PC2 before {label} (unticked)")
        if getattr(args, "beside_chain", ""):
            log.info(f"Refresh SKIPPED: {args.beside_chain}")
            status.set(st, "skipped", "chain running - using the book as the chain last refreshed it")
        else:
            log.info("Refresh UNTICKED: exporting from the workbook as it is right now")
            status.set(st, "skipped", "unticked - using the book as it is")
    check_controls(log, status, f"before {label} export")
    export = export_sheet(cfg, log, status, d, run_dir)
    info = dialer_review(d, export, log, status)
    check_controls(log, status, f"before {label} confirmation")
    if not dialer_confirm(d, log, status, run_id, info, Path(export["csv"])):
        return "CANCELLED"
    check_controls(log, status, f"before {label} email step")
    rec = dialer_email_send(cfg, d, log, status, info, Path(export["csv"]), run_id,
                            refreshed=bool(getattr(args, "refresh", False)))
    return "PASS" if rec.get("status") != "off" else "PASS (NOT EMAILED)"


# ----------------------------------------------------------------------------- 2026-12-01: a dialer beside a running cron chain
def chain_owner_kind() -> str:
    """Who owns chain.running right now: '' = nobody alive, 'dialer' = an on-demand dialer run, 'chain' = a cron chain (or other run)."""
    if not _running_pid_alive():
        return ""
    try:
        info = json.loads(RUNNING_FILE.read_text(encoding="utf-8"))
        ds = json.loads(DIALER_STATUS_PATH.read_text(encoding="utf-8"))
        if ds.get("result") == "RUNNING" and str(ds.get("run_id")) == str(info.get("run_id")):
            return "dialer"
    except Exception:  # noqa: BLE001
        pass
    return "chain"


def chain_status_now() -> dict:
    try:
        data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def chain_last_refresh(st: dict) -> str:
    """ISO time the running chain's last refresh finished OK ('' = none yet today)."""
    done = [str(s.get("finished")) for s in (st or {}).get("steps") or []
            if str(s.get("id", "")).endswith("_refresh") and s.get("status") == "pass" and s.get("finished")]
    return max(done) if done else ""


def take_side_dialer_lock(log: ChainLog, run_id: str, d: dict) -> None:
    """state/dialer.running - one beside-the-chain dialer at a time. Never touches chain.running."""
    if DIALER_SIDE_RUNNING.exists():
        try:
            info = json.loads(DIALER_SIDE_RUNNING.read_text(encoding="utf-8"))
            pid = int(info.get("pid") or 0)
        except Exception:  # noqa: BLE001
            info, pid = {}, 0
        if pid and pid != os.getpid() and pid_alive(pid):
            raise ChainStop(f"another dialer run is in progress ({info.get('label')}, pid {pid}) - one dialer at a time")
        log.warn(f"Old dialer.running file found (pid {pid} not alive) - taking it over")
    write_state_json(DIALER_SIDE_RUNNING, {"pid": os.getpid(), "run_id": run_id, "dialer_id": d["id"], "label": d["label"],
                                           "started": _now(), "beside_chain": True})


def release_side_dialer_lock() -> None:
    try:
        info = json.loads(DIALER_SIDE_RUNNING.read_text(encoding="utf-8"))
        if int(info.get("pid") or 0) == os.getpid():
            DIALER_SIDE_RUNNING.unlink()
    except Exception:  # noqa: BLE001
        pass


def main_dialer(args, cfg: dict) -> int:
    """python chain.py --dialer-id delinquent_LIST_ID_A|zero_pay [--refresh]. Never takes the daily chain lock. Never starts a bot.
    2026-12-01: started while the cron chain runs = a BESIDE run: own dialer.running + own flags, no refresh, chain untouched."""
    global STOP_FLAG, SKIP_FLAG, PAUSE_FLAG   # beside the chain only: this process watches the dialer's OWN flags
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    d = dialer_cfg(cfg, args.dialer_id)
    owner = chain_owner_kind()
    beside = owner == "chain"
    cst = chain_status_now() if beside else {}
    if beside:
        STOP_FLAG, SKIP_FLAG, PAUSE_FLAG = DIALER_SIDE_FLAGS["stop"], DIALER_SIDE_FLAGS["skip"], DIALER_SIDE_FLAGS["pause"]
        last = chain_last_refresh(cst)
        args.beside_chain = (f"the cron chain is running (run {cst.get('run_id') or '?'}): no extra refresh - exporting from the workbook as the "
                             f"chain last refreshed it ({('refresh finished ' + last.replace('T', ' ')) if last else 'no chain refresh finished yet today'})")
        args.refresh = False
    log_path = LOG_DIR / f"dialer_{d['id']}_{run_id}.log"
    log = ChainLog(log_path)
    flags = {"dry_run": True, "refresh": bool(args.refresh), "dialer_id": d["id"],
             "user": os.environ.get("USERNAME"), "host": os.environ.get("COMPUTERNAME")}
    log.info("=" * 78)
    log.info(f"PC2 CRON CHAIN - ON-DEMAND DIALER: {d['label']} -> PrivateCompany7 list {d.get('privatecompany7_list_id')} ({d.get('privatecompany7_list_name')})   run {run_id}")
    log.info("PrivateCompany7 upload: OFF (stub only - logs WOULD UPLOAD, uploads nothing). No bot is started.")
    log.info(f"Refresh first: {'YES (full PC2 Sheet Refresh)' if args.refresh else 'NO - use the workbook as it is'}")
    if beside:
        log.info(f"BESIDE THE CHAIN: {args.beside_chain}. Own lock state\\dialer.running + own flags (dialer_stop/skip/pause.flag); "
                 f"chain.running and the chain's stop/skip/pause flags are never touched. Read-only export, nothing is saved.")
    log.info(f"By {flags['user']} on {flags['host']}   log: {log_path}")
    log.info("=" * 78)
    status = ChainStatus(run_id, "dialer", True, log_path, flags)
    status.data.update(dialer_id=d["id"], dialer_label=d["label"], privatecompany7_list_id=d.get("privatecompany7_list_id"),
                       privatecompany7_list_name=d.get("privatecompany7_list_name"))
    if beside:
        status.data.update(beside_chain=cst.get("run_id") or True, chain_last_refresh=chain_last_refresh(cst))
    run_dir = EXPORT_DIR / f"{run_id}_{d['id']}"
    run_dir.mkdir(parents=True, exist_ok=True)
    result, err = "FAIL", ""
    t_start = time.time()
    try:
        if owner == "dialer":
            raise ChainStop("another dialer run is in progress - one dialer at a time")
        if beside:
            take_side_dialer_lock(log, run_id, d)
            cur = str(cst.get("current_step") or "")
        else:
            take_running_lock(log, run_id)
        status.publish = True
        status.save()
        result = run_dialer_flow(cfg, log, status, d, args, run_dir, run_id)
    except ChainSkip as sk:
        result = "CANCELLED"
        err = f"skipped from the panel ({sk})"
        log.warn(f"{d['label']} skipped from the panel ({sk}) - nothing was uploaded")
    except ChainStop as exc:
        err = str(exc)
        if status.data.get("stopped_by_user"):
            result = "STOPPED"
        log.fail(f"DIALER RUN STOPPED: {err}")
    except Exception as exc:  # noqa: BLE001
        import traceback
        err = f"{type(exc).__name__}: {exc}"
        log.fail(f"DIALER RUN CRASHED: {err}")
        for ln in traceback.format_exc().splitlines():
            log.fail("   " + ln)
    finally:
        status.finish(result, err)
        if beside:
            release_side_dialer_lock()   # never chain.running
        else:
            release_running_lock()
        _clear_confirm_files()
        for f in (SKIP_FLAG, STOP_FLAG):   # beside the chain: the dialer's OWN flags (rebound above)
            try:
                f.unlink()
            except OSError:
                pass
    return _report(log, status, result, err, t_start)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PC2 Cron Chain (dry run by default - see config.json real_start)")
    ap.add_argument("--dry-run", action="store_true", help="Force dry run even if real_start switches are on")
    ap.add_argument("--skip-refresh", action="store_true", help="TEST: do not refresh; use Test PC2 as it is now")
    ap.add_argument("--dialer", action="store_true", help="Ad hoc Delinquent Dialer: refresh, then the dialer step")
    ap.add_argument("--dialer-id", default="", choices=["", "delinquent_LIST_ID_A", "zero_pay"],
                    help="On-demand dialer (panel buttons): optional refresh -> export + checks -> your OK -> upload STUB (never uploads)")
    ap.add_argument("--refresh", action="store_true", help="with --dialer-id: run the full PC2 Sheet Refresh first")
    ap.add_argument("--override-lock", action="store_true", help="Owner only: run the chain again today")
    ap.add_argument("--only", default="", help="TEST: comma list of chain step ids to run (e.g. auth_cron)")
    ap.add_argument("--refresh-workbook", action="store_true",
                    help="Panel 'Refresh Workbook': ONLY the six refresh sheets + tags + sync + recalc + Save (workbook stays open). No cron/dialer")
    ap.add_argument("--ita-from", default="", help="one-time Inception Trans Auth cutoff override YYYY-MM-DD")
    ap.add_argument("--unattended", action="store_true", help="Scheduler mode (run_chain.bat): latest-start cutoff, a stale pause.flag stops the run")
    ap.add_argument("--any-day", action="store_true", help="Owner only: allow a LIVE run on a day not in main_chain.days")
    ap.add_argument("--reset-test-lock", action="store_true", help="PRACTICE only: rename today's practice lock + progress so a rehearsal can repeat")
    ap.add_argument("--show-plan", action="store_true", help="Print the main chain plan and every switch, start nothing")
    ap.add_argument("--resume", default="", choices=["", "e2"],
                    help="Re-run ONLY an end step of today's finished chain (e2 = Mail-In); no crons")
    ap.add_argument("--standby", action="store_true",
                    help="5:20 standby (task 'PC2 Cron Chain Standby'): run today's chain HERE only if no PC claimed it; with "
                         "--dry-run it only prints its decision")
    args = ap.parse_args(argv)

    for d in (LOG_DIR, STATE_DIR, EXPORT_DIR):
        d.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    if args.dialer_id:
        return main_dialer(args, cfg)
    if args.show_plan:
        return show_main_plan(cfg)
    if args.standby:
        return run_standby(args, cfg)
    if args.resume:
        _W().install_signal_handlers()
        return run_resume(args, cfg)
    if not (args.dialer or args.refresh_workbook):
        # 2026-10-19: the daily chain (all three crons) runs through run_main - the weekend-proven runner (pre-flight, data gate,
        # input checks, per-step switches, WHAT_HAPPENED, email + SMS, never restarts a started bot). The code below is now only the
        # ad hoc Delinquent Dialer and the panel's Refresh Workbook.
        _W().install_signal_handlers()
        return run_main(args, cfg)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    what = "dialer" if args.dialer else ("refresh" if args.refresh_workbook else "chain")
    log_path = LOG_DIR / f"{what}_{run_id}.log"
    log = ChainLog(log_path)
    real_cfg = bool(cfg.get("real_start")) and not args.dry_run
    dry = not real_cfg
    if args.dialer:
        kind = "dialer"
    elif args.refresh_workbook:
        kind = "refresh_workbook"
    else:
        kind = "chain_test" if (args.skip_refresh or args.only) else "chain"
        if dry and kind == "chain":
            kind = "chain_dry"  # a dry test never takes (or blocks) the real daily chain lock
    flags = {"dry_run": dry, "skip_refresh": args.skip_refresh, "override_lock": args.override_lock,
             "only": args.only, "user": os.environ.get("USERNAME"), "host": os.environ.get("COMPUTERNAME")}

    log.info("=" * 78)
    log.info(f"PC2 CRON CHAIN - {'DELINQUENT DIALER (ad hoc)' if args.dialer else 'DAILY CHAIN'}   run {run_id}")
    log.info(f"Bot starts: {'DRY RUN - nothing will be started, only logged' if dry else 'REAL (per-bot switches apply)'}")
    log.info(f"Refresh: {'SKIPPED (--skip-refresh test)' if args.skip_refresh else 'full PC2 Sheet Refresh before every bot'}")
    log.info(f"By {flags['user']} on {flags['host']}   log: {log_path}")
    log.info("=" * 78)
    status = ChainStatus(run_id, kind, dry, log_path, flags)
    run_dir = EXPORT_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = None
    result, err = "FAIL", ""
    t_start = time.time()
    try:
        take_running_lock(log, run_id)
        try:   # read-only WARN (2026-10-17): another Command Center bot's finish-time Chrome cleanup can kill this chain's bot browsers
            fp = PW.foreign_now([os.getpid()], (cfg.get("command_center") or {}).get("hub_dist", ""))
            if fp:
                log.warn(f"{len(fp)} other Command Center bot / chromedriver process(es) are running on this PC ({PW.describe(fp)}). When one "
                         f"finishes or stops, its global Chrome cleanup can kill this chain's bot browsers. The chain never touches them.")
        except Exception:  # noqa: BLE001
            pass
        if kind not in ("dialer", "refresh_workbook"):
            override = args.override_lock or consume_override_once(log)
            lock_path = check_daily_lock(log, kind, override, run_id)
        status.publish = True
        status.save()
        if args.refresh_workbook:
            status.set_plan([("refresh_workbook_refresh", "Refresh Workbook (6 sheets, tags, sync, recalc, Save)")])
            run_refresh_resilient(cfg, log, status, "refresh_workbook_refresh",
                                  "Refresh Workbook (6 sheets, tags, sync, recalc, Save)", False, allow_resume=False)
            steps = []
        elif args.dialer:
            steps = [cfg["delinquent_dialer"]]
        else:
            steps = list(cfg["chain"])
            if args.only:
                want = {s.strip() for s in args.only.split(",") if s.strip()}
                steps = [s for s in steps if s["id"] in want]
        n = len(steps)
        plan = []
        for step in steps:
            b = (cfg.get("bots") or {}).get(step.get("bot"), {})
            if step.get("refresh_before", True):
                plan.append((f"{step['id']}_refresh", f"Refresh Test PC2 before {step['label']}"))
            if step.get("ita_update_before_export"):
                plan.append((f"{step['id']}_ita", "Inception Trans Auth update"))
            plan += [(f"{step['id']}_export", f"Export '{step.get('sheet')}' to CSV + row checks"),
                     (f"{step['id']}_locate", f"Locate {b.get('name', step.get('bot'))}"),
                     (f"{step['id']}_start", f"Start {b.get('name', step.get('bot'))}"),
                     (f"{step['id']}_wait", f"Wait for {b.get('name', step.get('bot'))} to finish")]
        if steps:
            status.set_plan(plan)
        prog = DayProgress(kind)
        for i, step in enumerate(steps, start=1):
            if prog.done(step["id"], "bot_done"):
                log.ok(f"STEP {i}/{n} SKIPPED - already finished earlier today: {step['label']} "
                       f"(run {prog.data[step['id']]['bot_done']['run_id']}). A finished cron is never run twice.")
                st_skip = status.add(f"{step['id']}_wait", f"{step['label']} - already finished today")
                status.set(st_skip, "skipped", "already finished earlier today (resume)")
                continue
            try:
                run_one_step(cfg, log, status, step, i, n, prog, run_dir, args, dry, run_id)
            except ChainSkip as sk:
                log.warn(f"STEP {i}/{n} SKIPPED from the panel ({sk}): {step['label']}")
                ids = {p["id"] for p in status.data.get("plan") or []}
                have = {s["id"] for s in status.data["steps"]}
                for pid in [p for p in (status.data.get("plan") or []) if p["id"].startswith(step["id"] + "_")]:
                    if pid["id"] not in have and pid["id"] in ids:
                        status.set(status.add(pid["id"], pid["label"]), "skipped", "skipped from the panel")
        result = "PASS (DRY RUN)" if dry else "PASS"
        if args.refresh_workbook:
            result = "PASS"
        if status.data.get("incomplete") and not dry:   # a bot finished but did not attempt all its rows (alert-only bots)
            result, err = "INCOMPLETE", incomplete_summary(status.data)
            log.fail(f"CHAIN INCOMPLETE: {err}")
    except ChainIncomplete as exc:
        err, result = str(exc), "INCOMPLETE"
        log.fail(f"CHAIN INCOMPLETE: {err}")
    except ChainStop as exc:
        err = str(exc)
        if status.data.get("stopped_by_user"):
            result = "STOPPED"
        log.fail(f"CHAIN STOPPED: {err}")
    except Exception as exc:  # noqa: BLE001
        import traceback
        err = f"{type(exc).__name__}: {exc}"
        log.fail(f"CHAIN CRASHED: {err}")
        for ln in traceback.format_exc().splitlines():
            log.fail("   " + ln)
    finally:
        status.finish(result, err)
        update_daily_lock(lock_path, run_id, result)
        release_running_lock()
        for f in (SKIP_FLAG, STOP_FLAG):
            try:
                f.unlink()
            except OSError:
                pass
    return _report(log, status, result, err, t_start)


def input_gate(cfg: dict, log: ChainLog, status: "ChainStatus", step: dict, export: dict, run_id: str | None) -> None:
    """Weekday input gate (config.json -> input_checks, 2026-10-15), run on the export BEFORE its bot starts.
    STOP: row floor / ceiling, reject share. WARNING only: row count >15% away from the last good run. A step with no entry in
    input_checks (dialers) is not gated. Auth Inhouse: rejects whose reason starts with 'PrivateCompany2 loan' belong to the separate
    5% PrivateCompany2 check and are left out of the reject share. The 5% PrivateCompany2 check itself is unchanged (apply_row_checks)."""
    ic = (cfg.get("input_checks") or {}).get(step.get("id"))
    if not isinstance(ic, dict):
        return
    rows, rej = int(export["rows"]), int(export["rejected"])
    est = next((s for s in status.data["steps"] if s["id"] == f"{step['id']}_export"), None)
    share_rej = None
    pref = ic.get("ignore_reject_reason_prefixes") or []
    if pref and rej:
        share_rej = T.nonprivatecompany2_rejects((est or {}).get("rejected_csv"), list(pref))
    csv_p = export.get("csv")
    last = T.load_last_good(STATE_DIR, EXPORT_DIR, step, exclude_dir=Path(str(csv_p)).parent if csv_p else None)
    problems, warnings, share = T.evaluate(ic, rows, rej, last["rows"] if last else None, share_rej)
    log.info(f"Input check '{step['sheet']}': {rows:,} rows for the bot (limits {int(ic.get('min_rows', 1)):,}-{int(ic.get('max_rows') or 0):,}), "
             f"{rej:,} rejected" + (f" ({share_rej:,} counted toward the {float(ic['max_reject_share']):.0%} stop)" if share_rej is not None else "")
             + f", reject share {share:.2%}"
             + (f"; last good {last['rows']:,} rows ({last['source']})" if last else "; no earlier count to compare with"))
    for w in warnings:
        log.warn(f"INPUT WARNING '{step['sheet']}': {w}")
    if est is not None and warnings:
        est["warning"] = "; ".join(warnings)
        status.save()
    if problems:
        if est is not None:
            status.set(est, "fail", "input check: " + "; ".join(problems)[:300])
        log.fail("INPUT CHECK FAILED: " + "; ".join(problems))
        raise ChainStop(f"Input check failed for '{step['sheet']}': " + "; ".join(problems) + " - nothing sent to the bot")
    T.save_last_good(STATE_DIR, step, rows, run_id, datetime.now().isoformat(timespec="seconds"))
    log.ok(f"Input check passed for '{step['sheet']}'")


def run_one_step(cfg, log, status, step, i, n, prog, run_dir, args, dry, run_id) -> None:
    """LEGACY single-step runner (before 2026-10-19). main() now runs the chain through run_main_step(); kept for the older tests."""
    check_controls(log, status, f"before step {i}/{n}")
    log.step(f"STEP {i}/{n}: {step['label']}")
    if step.get("refresh_before", True):
        run_refresh_resilient(cfg, log, status, f"{step['id']}_refresh", f"Refresh Test PC2 before {step['label']}",
                              args.skip_refresh, bot_started=prog.done(step["id"], "bot_started"))
    else:
        log.info("No refresh before this step (by design): exporting from the workbook as it is right now")
    if step.get("ita_update_before_export"):
        if prog.done(step["id"], "ita_done"):
            log.ok("Inception Trans Auth update SKIPPED - already done earlier today (resume)")
        else:
            check_controls(log, status, f"step {i}/{n} before Inception Trans Auth update")
            run_ita(cfg, log, status, step, run_dir, args)
            prog.mark(step["id"], "ita_done", run_id)
    check_controls(log, status, f"step {i}/{n} before export")
    export = export_sheet(cfg, log, status, step, run_dir)
    input_gate(cfg, log, status, step, export, run_id)
    check_controls(log, status, f"step {i}/{n} before bot start")
    if prog.done(step["id"], "bot_started"):
        log.warn(f"{step['label']}: this bot was started earlier today but did not finish - starting it again "
                 f"for what is left (the bot skips loans already attempted today)")
    prog.mark(step["id"], "bot_started", run_id)
    run_bot(cfg, log, status, step, export, run_dir, dry_flag=dry)    # raises ChainIncomplete when a stop-bot did not attempt its rows
    if any(x.get("step_id") == step["id"] for x in status.data.get("incomplete") or []):
        log.warn(f"STEP {i}/{n} done but INCOMPLETE: {step['label']} (not marked finished: a re-run starts it again for what is left)")
    else:
        prog.mark(step["id"], "bot_done", run_id)
        log.ok(f"STEP {i}/{n} done: {step['label']}")


def _report(log, status, result, err, t_start) -> int:
    log.info("")
    log.info("=" * 78)
    log.info(f"CHAIN RESULT: {result}   ({_hms(time.time() - t_start)})" + (f"   reason: {err}" if err else ""))
    for s in status.data["steps"]:
        log.info(f"   {s['status'].upper():<9} {s['label']}" + (f"  - {s['detail']}" if s.get("detail") else ""))
    for e in (status.data.get("auto_resume") or {}).get("events") or []:
        log.info(f"   AUTO-RESUME {str(e.get('at'))[11:16]}  {e.get('text')}")
    log.info("=" * 78)
    return 0 if result.startswith("PASS") or result == "NOT_OWNER" else 1




# ============================================================================= MAIN CHAIN RUNNER (2026-10-19, Owner)
# "once the cron goes live it will be just the main chain cron, with all three". The daily chain (python chain.py, run_chain.bat, the
# 'PC2 Cron Chain' task, 5:05 AM every day since 2026-10-22, was 7:30 AM) now runs with everything the weekend runner proved live on 10/17 + 10/18, plus the Auth Inhouse step:
#   refresh -> PrivateCompany2 Collection Cron ('privatecompany2 Cron') -> refresh -> [ITA] -> Auth Inhouse Cron (Auth Cron Bot on 'Auth Inhouse Cron')
#   -> refresh -> Auth Cron (Auth Cron Bot on 'Auth Cron')
# Re-used from weekend.py (read-only helpers, same code paths the live weekend ran): refresh data gate, bounded pause, Excel / process
# probes, reject breakdown, email (Owner only), signal handlers. weekend.py itself is NOT changed.
# SWITCHES (nothing here turns anything on):  a cron really starts only when
#   config real_start (top)  AND  bots.<bot>.real_start  AND  main_chain.steps.<step>.real_start  AND the bot is confirmed, and no --dry-run.
#   Auth Inhouse Cron and Auth Cron share the 'auth-cron' bot, so the per-STEP switch is what keeps Auth Inhouse in practice on its own.
MAIN_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MAIN_STEP_KEYS = ("reject_nf", "numeric_id", "reject_duplicate_ids")


def _W():
    import weekend as W   # lazy: weekend.py imports chain.py
    return W


def _S():
    import weekend_safeguards as S
    return S


def _SMS():
    import sms_notify as SMS
    return SMS


def main_profile(cfg: dict) -> dict:
    """The main chain's settings in the same shape the weekend runner's helpers expect. Built from config.json: 'chain' (steps),
    'main_chain' (per-step switches + extras, notify, refresh gate, safeguards, watchdog), the TOP real_start and bots.<id>.real_start,
    'auto_resume' and 'input_checks'. A copy - config.json is never modified."""
    import copy
    mc = cfg.get("main_chain")
    if not isinstance(mc, dict):
        raise ChainStop("config.json has no 'main_chain' block")
    prof = copy.deepcopy(mc)
    over = mc.get("steps") or {}
    steps = []
    for s in cfg.get("chain") or []:
        s2 = copy.deepcopy(s)
        o = over.get(s["id"]) or {}
        for k in MAIN_STEP_KEYS:
            if k in o:
                s2[k] = bool(o[k])
        s2["real_start"] = bool(o.get("real_start", False))          # missing = practice
        if o.get("label"):
            s2["label"] = str(o["label"])
        s2["name"] = o.get("name") or (cfg.get("bots") or {}).get(s.get("bot"), {}).get("name") or s["id"]
        steps.append(s2)
    prof["chain"] = steps
    prof["real_start"] = bool(cfg.get("real_start"))
    prof["auto_resume"] = copy.deepcopy(cfg.get("auto_resume") or {})
    prof["input_checks"] = copy.deepcopy(cfg.get("input_checks") or {})
    prof.setdefault("days", list(MAIN_DAYS))
    bots = {}
    for bid in dict.fromkeys(s["bot"] for s in steps):
        b = {k: v for k, v in ((mc.get("bots") or {}).get(bid) or {}).items() if k != "real_start"}
        b["real_start"] = bool((cfg.get("bots") or {}).get(bid, {}).get("real_start"))   # the bot switch stays at the top of config.json
        b["name"] = (cfg.get("bots") or {}).get(bid, {}).get("name", bid)
        bots[bid] = b
    prof["bots"] = bots
    return prof


def main_effective_cfg(cfg: dict, prof: dict) -> dict:
    """A COPY of config.json for the run: main_chain.bots overrides (timeouts, worker count) merged into bots.<id> (real_start is
    never taken from main_chain), and 'chain' = the steps with their main_chain extras."""
    import copy
    e = copy.deepcopy(cfg)
    for bid, over in ((cfg.get("main_chain") or {}).get("bots") or {}).items():
        if bid not in e.get("bots", {}):
            continue
        base = dict(e["bots"][bid])
        over = {k: v for k, v in dict(over).items() if not str(k).startswith("_") and k not in ("real_start", "expected_version")}
        if isinstance(over.get("job"), dict):
            base["job"] = {**(base.get("job") or {}), **over.pop("job")}
        base.update(over)
        e["bots"][bid] = base
    e["chain"] = copy.deepcopy(prof["chain"])
    return e


def main_is_live(prof: dict, args) -> bool:
    return bool(prof.get("real_start")) and not getattr(args, "dry_run", False)


def step_mode(ecfg: dict, step: dict, live: bool) -> tuple[bool, str]:
    """(really start this cron?, why not). Practice for the whole run, or for this one step when its own switch is off."""
    if not live:
        return False, "practice run"
    b = (ecfg.get("bots") or {}).get(step.get("bot")) or {}
    why = []
    if not b.get("real_start"):
        why.append(f"bots.{step.get('bot')}.real_start false")
    if not b.get("confirmed"):
        why.append("bot not confirmed")
    if not step.get("real_start"):
        why.append(f"main_chain.steps.{step['id']}.real_start false")
    return (not why), ", ".join(why)


def main_plan(ecfg: dict, steps: list[dict]) -> list[tuple[str, str]]:
    plan = []
    for step in steps:
        bname = (ecfg.get("bots") or {}).get(step.get("bot"), {}).get("name", step.get("bot"))
        name = f"{step['name']} ({bname} bot)" if step.get("name") and step["name"] != bname else bname
        if str(step.get("not_before_hhmm") or "").strip():
            plan.append((f"{step['id']}_not_before",
                         f"Wait until {step['not_before_hhmm']} to start {step.get('name') or step['label']} (SDIR may run)"))
            plan.append((f"{step['id']}_sdir_wait",
                         f"Wait for SDIR / Clark Kent to finish before {step.get('name') or step['label']}"))
        if step.get("refresh_before", True):
            plan.append((f"{step['id']}_refresh", f"Refresh Test PC2 before {step['label']}"))
        if step.get("ita_update_before_export"):
            plan.append((f"{step['id']}_ita", "Inception Trans Auth update"))
        plan += [(f"{step['id']}_export", f"Export '{step.get('sheet')}' to CSV + row checks"),
                 (f"{step['id']}_locate", f"Locate {name}"),
                 (f"{step['id']}_start", f"Start {name}"),
                 (f"{step['id']}_wait", f"Wait for {name} to finish")]
    return plan


# ----------------------------------------------------------------------------- 2026-10-23 auto-open Test PC2 (Owner)
# Owner 10/23: "Have the chain open Test PC2 itself if it isn't open" / "i will leave it open but if it isn't open the chain will have to
# open it.. and account for the delay it takes for it to load". Pre-flight calls ensure_test_pc2_open() only when Excel is running
# (and responding) without Test PC2, or Excel is not running at all. scripts\open_test_pc2.ps1 opens it through Excel COM (never
# openpyxl, never a rewrite of the file), in the Excel that is already running (other workbooks untouched) or in an Excel it starts,
# then waits with the refresh bot's own READY gate (Ready + calculation done, held STABLE seconds). Measured 10/23 2:11 PM on a copy
# of the 295 MB workbook in a separate hidden Excel: Workbooks.Open 56 s, Ready + calculation done at once after that. Limits below
# are ~15x that. The workbook (and an Excel the chain started) is LEFT OPEN after the run; the chain never closes Excel. excel.exe
# is in procsafe.PROTECTED, so no cleanup can ever end it, and the chain's time limit ends only its own PowerShell.
AUTOOPEN_SCRIPT = SCRIPTS / "open_test_pc2.ps1"
AUTOOPEN_DEFAULTS = {"enabled": True, "ready_timeout_s": 900, "stable_s": 10, "attach_wait_s": 60, "open_budget_s": 900,
                     "heartbeat_s": 60}
AUTOOPEN_FIX = ("Open Test PC2 in Excel by hand on HUB-PC (from OneDrive on the Desktop), let it finish loading, then run the "
                "chain again. Nothing was refreshed, exported or started.")


def autoopen_policy(prof: dict) -> dict:
    pol = {**AUTOOPEN_DEFAULTS, **((prof or {}).get("excel_autoopen") or {})}
    pol["enabled"] = bool(pol.get("enabled"))
    return pol


def autoopen_total_timeout(pol: dict) -> int:
    """Hard limit for the opener's PowerShell: attach wait + the open itself + the READY wait + 2 min of slack."""
    return int(float(pol["attach_wait_s"]) * 2 + float(pol["open_budget_s"]) + float(pol["ready_timeout_s"]) + 120)


def _autoopen_run(wb: Path, pol: dict, log=None) -> dict:
    """Run scripts\\open_test_pc2.ps1 (the only thing that touches Excel). Returns its RESULT dict. Never raises.
    Refuses under unittest/pytest (tests patch this function) so a test can never open a workbook in a real Excel."""
    if PW.under_test():
        return {"outcome": "failed", "stage": "test", "reason": "auto-open is not run under tests (patch chain._autoopen_run)"}
    if not AUTOOPEN_SCRIPT.is_file():
        return {"outcome": "failed", "stage": "script", "reason": f"opener script missing: {AUTOOPEN_SCRIPT}"}
    limit = autoopen_total_timeout(pol)
    args = ["-File", str(AUTOOPEN_SCRIPT), "-Path", str(wb), "-ReadyTimeoutSec", str(int(pol["ready_timeout_s"])),
            "-StableSec", str(int(pol["stable_s"])), "-AttachWaitSec", str(int(pol["attach_wait_s"])),
            "-GateScript", str(SCRIPTS / "pc2_excel_gate.ps1")]
    try:
        cp = ps_run(args, timeout=limit)
    except subprocess.TimeoutExpired:
        return {"outcome": "failed", "stage": "timeout",
                "reason": (f"opening Test PC2 did not finish within {limit // 60} min - Excel may be showing a dialog (nothing was "
                           f"clicked) or is still loading; Excel itself was not stopped")}
    except Exception as exc:  # noqa: BLE001
        return {"outcome": "failed", "stage": "spawn", "reason": f"could not run the opener: {type(exc).__name__}: {str(exc)[:160]}"}
    res = None
    for ln in (cp.stdout or "").splitlines():
        ln = ln.strip()
        if ln.startswith("RESULT "):
            try:
                res = json.loads(ln[7:])
            except ValueError:
                res = None
        elif ln and log is not None:
            log.info(f"open Test PC2: {ln[:300]}")
    if not isinstance(res, dict):
        err = (cp.stderr or "").strip().splitlines()
        return {"outcome": "failed", "stage": "no_result",
                "reason": f"the opener ended (exit {cp.returncode}) without a result: {(err[-1] if err else '')[:200]}"}
    return res


def ensure_test_pc2_open(wb: Path, pol: dict, log, status, runner=None, clock=time.time) -> dict:
    """Open Test PC2 (runner = _autoopen_run) while keeping the run's status fresh (a heartbeat every heartbeat_s, so the panel and
    the watchdog see it is alive during a slow open). Records the result in status.data['excel_autoopen'] and state\\excel_autoopen\\.
    Never raises."""
    import threading
    runner = runner or _autoopen_run
    box: dict = {}
    t0 = clock()
    started = datetime.now()

    def work():
        try:
            box["res"] = runner(wb, pol, log)
        except Exception as exc:  # noqa: BLE001
            box["res"] = {"outcome": "failed", "stage": "error", "reason": f"{type(exc).__name__}: {str(exc)[:200]}"}

    th = threading.Thread(target=work, name="pc2-autoopen", daemon=True)
    msg = "Pre-flight: Test PC2 is not open - opening it in Excel (about a minute for the ~300 MB file; waiting until Excel is ready)"
    status.now(msg)
    th.start()
    beat = max(1.0, float(pol.get("heartbeat_s") or 60))
    while th.is_alive():
        th.join(beat)
        if th.is_alive():
            status.now(f"{msg} - {_hms(clock() - t0)} so far")
            log.info(f"pre-flight: still opening Test PC2 ({_hms(clock() - t0)} so far)")
    res = dict(box.get("res") or {"outcome": "failed", "stage": "error", "reason": "no result"})
    res["started_at"] = started.isoformat(timespec="seconds")
    res["took_s"] = round(clock() - t0, 1)
    record_autoopen(status, res)
    return res


def autoopen_line(res: dict) -> str:
    """One plain line for the log, the status file, WHAT_HAPPENED.txt and the report."""
    o = res.get("outcome")
    at = str(res.get("started_at") or "")[11:16]
    if o == "already_open_preflight":
        return "Test PC2 was already open in Excel at pre-flight - the chain did not open it"
    if o in ("opened", "already_open"):
        what = "OPENED by the chain" if o == "opened" else "found already open by the chain's opener (opened by someone just before)"
        bits = [f"Test PC2 was not open at pre-flight; {what} at {at}", res.get("how") or ""]
        if res.get("open_s") is not None:
            bits.append(f"Workbooks.Open took {res['open_s']}s")
        if res.get("ready_s") is not None:
            bits.append(f"Excel READY + calculation done {res['ready_s']}s later (calculation {res.get('calc_mode') or '?'})")
        bits.append("left open after the run")
        return "; ".join(b for b in bits if b)
    return (f"Test PC2 was not open and the chain could NOT open it (tried at {at}, stage {res.get('stage')}): "
            f"{res.get('reason') or 'unknown'}")


def record_autoopen(status, res: dict) -> None:
    res["line"] = autoopen_line(res)
    try:
        status.data["excel_autoopen"] = res
        status.save()
    except Exception:  # noqa: BLE001
        pass
    if res.get("outcome") == "already_open_preflight":
        return
    try:
        d = STATE_DIR / "excel_autoopen"
        d.mkdir(parents=True, exist_ok=True)
        day = str(res.get("started_at") or _now())[:10]
        p = d / f"excel_autoopen_{day}.json"
        try:
            hist = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            hist = []
        if res.get("started_excel") and res.get("excel_pid"):
            try:
                res["excel_pid_created_at"] = PS.created_at(int(res["excel_pid"]))
            except Exception:  # noqa: BLE001
                pass
        hist.append(res)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(hist, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass


def main_preflight(ecfg: dict, prof: dict, args, live: bool, log: "ChainLog", status: "ChainStatus") -> None:
    """Everything that can be checked BEFORE the first refresh, without touching Excel or Chrome (the weekend pre-flight, for three
    crons). Collects every problem, then stops once. 2026-10-23: the one exception - when Test PC2 is not open, it is opened in
    Excel (ensure_test_pc2_open) and the checks continue only after Excel reports READY with calculation done."""
    import configparser
    W, SMS = _W(), _SMS()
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
    wd = W.WEEKDAY_NAMES[now.weekday()]
    log.info(f"chain build {CHAIN_BUILD} on {os.environ.get('COMPUTERNAME', '?')} (procsafe {PS.VERSION})")
    log.info(f"Mode: {'LIVE - crons whose switches are on WILL be started' if live else 'PRACTICE - nothing is started (WOULD START lines only)'}"
             f"   |   today is {wd} {now:%m/%d/%Y}   |   {'UNATTENDED (scheduler)' if getattr(args, 'unattended', False) else 'started by hand/panel'}")
    days = prof.get("days") or MAIN_DAYS
    if live and wd not in days:
        if getattr(args, "any_day", False) and is_owner():
            warn(f"today is {wd}: main_chain.days is {days} - allowed by --any-day (Owner)")
        else:
            bad(f"today is {wd}; a LIVE main chain run is only allowed on {days} (Owner can add --any-day)")
    else:
        ok(f"day {wd}")
    if getattr(args, "unattended", False) and prof.get("latest_start_hhmm"):
        hh, mm = (int(x) for x in str(prof["latest_start_hhmm"]).split(":"))
        if (now.hour, now.minute) > (hh, mm):
            bad(f"unattended start at {now:%H:%M} is after the {prof['latest_start_hhmm']} latest-start cutoff - not running")
        else:
            ok(f"start time {now:%H:%M} is before the {prof['latest_start_hhmm']} cutoff")

    # switches: the bot switches must agree (like the weekend); a STEP switch may keep one cron in practice inside a live run
    steps = list(ecfg["chain"])
    bot_flags = {bid: bool((ecfg.get("bots") or {}).get(bid, {}).get("real_start")) for bid in dict.fromkeys(s["bot"] for s in steps)}
    modes = {s["id"]: step_mode(ecfg, s, live) for s in steps}
    if live:
        off = [bid for bid, v in bot_flags.items() if not v]
        if off:
            bad(f"real_start (top of config.json) is ON but bot switch(es) {off} are OFF - set every chain bot or none (mixed = refused)")
        elif not any(m[0] for m in modes.values()):
            bad("real_start is ON but every main_chain.steps.<step>.real_start is OFF - nothing would start for real (refused)")
        else:
            practice = [s.get("name") or s["id"] for s in steps if not modes[s["id"]][0]]
            if practice:
                warn(f"PARTIAL LIVE: {', '.join(practice)} will run in PRACTICE inside this live run (WOULD START only, its list is still "
                     f"exported and checked; nothing is paid on it) because its own step switch is off ("
                     + "; ".join(modes[s['id']][1] for s in steps if not modes[s['id']][0]) + ")")
            ok("live switches: " + ", ".join(f"{s.get('name') or s['id']}={'LIVE' if modes[s['id']][0] else 'practice'}" for s in steps))
        if getattr(args, "skip_refresh", False) or getattr(args, "only", ""):
            bad("--skip-refresh / --only are practice-only test flags; a live run always refreshes and runs the whole chain")
    else:
        ok(f"practice: nothing will be started (real_start={bool(prof.get('real_start'))}, bots={bot_flags}, "
           f"steps={ {s['id']: bool(s.get('real_start')) for s in steps} }, --dry-run={bool(getattr(args, 'dry_run', False))})")

    if PAUSE_FLAG.exists():
        if getattr(args, "unattended", False):
            bad("state\\pause.flag exists - an unattended run must not wait forever on a stale pause (press Resume in the panel, "
                "or delete state\\pause.flag, then run again). Nothing was refreshed, exported or started.")
        else:
            warn("state\\pause.flag exists - the run will WAIT at the first checkpoint until you press Resume")
    else:
        ok("no pause.flag")
    if getattr(args, "unattended", False):
        for f in (STOP_FLAG, SKIP_FLAG):
            if f.exists():
                warn(f"stale {f.name} from before this run started - removed")
                try:
                    f.unlink()
                except OSError:
                    pass

    try:
        gb = W.free_gb(Path.home() / "Downloads")
        floor = float(prof.get("min_free_gb", 3))
        (ok if gb >= floor else bad)(f"free disk space {gb:,.1f} GB (needs {floor:g} GB for downloads + safety copies)")
    except Exception as exc:  # noqa: BLE001
        warn(f"could not read free disk space: {exc}")

    try:   # 2026-10-23: the 4:45 AM health check (H:, program start time, memory, stuck checks) - logged, never blocks the run
        import morning_health_check as MH
        lvl, line = MH.read_status_for_chain()
    except Exception as exc:  # noqa: BLE001
        lvl, line = "info", f"4:45 AM health check result not read ({type(exc).__name__})"
    {"ok": ok, "warn": warn}.get(lvl, lambda m: log.info(f"pre-flight info  {m}"))(line)

    wb = Path(ecfg.get("workbook_local_path") or "")
    if wb.is_file():
        ok(f"workbook file found: {wb.name}")
    else:
        bad(f"workbook file not found: {wb}")
    xwaits = (prof.get("excel_check") or {}).get("retry_waits_seconds")
    ex = W.excel_state_retry(log, waits=xwaits)
    wname = Path(ecfg.get("workbook_name") or wb.name).name
    wstem = Path(wname).stem
    tries = f" after {ex.get('attempts')} looks" if int(ex.get("attempts") or 1) > 1 else ""

    # 2026-12-04 (Owner: "it should just be using the shared copy version"): Owner's Excel held the SHARED Test PC2 all night;
    # this check read his lock file as "open here", so the chain never opened the shared file and the refresh used another
    # copy with the same name. A lock held by ANOTHER user now stops the run and says who has it open.
    other_owner = foreign_owner = ""          # other_owner: another user's owner file; foreign_owner: ...and it really holds the file
    if wb.is_file() and W.workbook_owner_files(wb):
        _owner = W.workbook_owner_name(wb)
        if W.owner_is_this_user(_owner) is False:
            other_owner = _owner
            if W.workbook_write_locked(wb):
                foreign_owner = _owner
            else:
                log.info(f"pre-flight: Test PC2 owner file names {_owner} but nothing holds the file (stale) - not counted as open")

    def wb_evidence(state: dict) -> list[str]:
        ev = []
        if any(wstem and wstem.lower() in t.lower() for t in state.get("titles") or []):
            ev.append("window title")
        if wb.is_file() and not other_owner:
            owners = W.workbook_owner_files(wb)
            if owners:
                ev.append(f"Excel owner file {owners[0]}")
            if W.workbook_write_locked(wb):
                ev.append("file is held open for editing")
        return ev

    pol_open = autoopen_policy(prof)
    if ex.get("running") is None:
        msg = f"could not look at Excel{tries} ({ex.get('error')}) - cannot confirm Excel is running with '{wname}' open"
        (bad if (live or getattr(args, "unattended", False)) else warn)(msg)
    elif ex["running"] and not ex["all_responding"]:
        bad(f"Excel is NOT RESPONDING (hung){tries} - not starting anything; close/recover Excel by hand first")
    elif foreign_owner:
        bad(f"Test PC2 ({wb}) is open in {foreign_owner}'s Excel, so this PC can only open it read-only and the refresh could "
            f"not save. The chain only uses that shared file and does not use any other copy. Close Test PC2 in "
            f"{foreign_owner}'s Excel, then run again. Nothing was refreshed, exported or started.")
    else:
        evidence = wb_evidence(ex) if ex["running"] else []
        if evidence:
            ok(f"Excel is running, responding, and '{wname}' is open ({'; '.join(evidence)}){tries}")
            record_autoopen(status, {"outcome": "already_open_preflight", "started_at": _now()})
        else:
            base = (f"Excel is NOT RUNNING - '{wname}' is not open" if not ex["running"] else
                    f"Excel is running but the Test PC2 workbook '{wname}' is NOT OPEN")
            if not pol_open["enabled"]:
                bad(f"{base}. Open Test PC2 in Excel and let it finish loading, then run again (main_chain.excel_autoopen.enabled is "
                    f"false). Nothing was refreshed, exported or started.")
            elif not wb.is_file():
                bad(f"{base}, and the chain cannot open it: the workbook file is not at {wb} (config.json workbook_local_path). "
                    + AUTOOPEN_FIX)
            else:
                log.info(f"pre-flight: {base} - the chain opens it now through Excel COM (limits: READY wait "
                         f"{int(pol_open['ready_timeout_s'])}s, whole open {autoopen_total_timeout(pol_open) // 60} min)")
                res = ensure_test_pc2_open(wb, pol_open, log, status)
                log.info(f"pre-flight: {res.get('line')}")
                if res.get("outcome") in ("opened", "already_open"):
                    ex2 = W.excel_state_retry(log, waits=xwaits)
                    ev2 = wb_evidence(ex2) if ex2.get("running") and ex2.get("all_responding") else []
                    if ev2:
                        ok(f"{res.get('line')} ({'; '.join(ev2)})")
                    else:
                        bad(f"{base}; the chain opened it ({res.get('how')}) but the Excel check still cannot see it open and "
                            f"responding ({W._describe_excel(ex2)}). " + AUTOOPEN_FIX)
                else:
                    bad(f"{base}, and the chain could NOT open it ({res.get('stage')}): {res.get('reason')}. " + AUTOOPEN_FIX)

    rc = ecfg["refresh"]
    (ok if (Path(rc["bot_dir"]) / "run.py").is_file() else bad)(
        "PC2 Sheet Refresh Bot found" if (Path(rc["bot_dir"]) / "run.py").is_file() else f"PC2 Sheet Refresh Bot not found: {rc['bot_dir']}")
    rp = refresh_processes(log)
    if rp is None:
        warn("could not check whether a refresh is running - the chain checks again (and waits) before every refresh")
    elif rp:
        warn("a refresh is already running - the chain will WAIT for it")
    else:
        ok("no refresh running")
    runners = W.bot_runner_processes(log)
    if runners is None:
        bad("could not check whether a bot runner is already running (process check did not answer after retries) - not starting "
            "a bot that could work the same loans as one still running")
    elif runners:
        bad(f"a bot runner is already running ({runners[0][:120]}) - not starting a second one on top of it")
    else:
        ok("no bot runner already running")
    foreign = W.foreign_processes(os.getpid(), ecfg)
    if foreign is None:
        warn("could not check for other Command Center bots / chromedrivers (process check did not answer). If one is running, "
             "its finish-time Chrome cleanup can kill this chain's bot browsers")
    elif foreign:
        warn(f"{len(foreign)} other Command Center bot / chromedriver process(es) are running on this PC ({PW.describe(foreign)}). When a Command "
             f"Center bot finishes or stops it runs a GLOBAL Chrome cleanup that can kill this chain's bot browsers (10/17: Clark Kent's finish "
             f"killed Auth Cron's 12 Chrome sessions). Let them finish before the crons start - the chain never touches them")
    else:
        ok("no other Command Center bot or chromedriver running (nothing that could clean up the chain's browsers)")

    hub = Path(ecfg["command_center"]["hub_dist"])
    (ok if hub.is_dir() else bad)("Command Center folder reachable" if hub.is_dir() else f"Command Center folder not found: {hub}")
    for bid in bot_flags:
        found = locate_bot(ecfg, log, bid, None)
        probs = list(found["problems"])
        want = (prof.get("bots") or {}).get(bid, {}).get("expected_version")
        if want and found.get("version") != want:
            # 2026-11-29 Owner: a version change is a WARNING, not a stop ("make it a warning"). 11/29 the approved
            # PrivateCompany2 v2.0.17 fix was installed without bumping this pin and the whole morning chain refused to start.
            warn(f"{found['name']}: version is {found.get('version')} but main_chain.bots.{bid}.expected_version is {want} "
                 f"- running it anyway (version change is a warning only); update expected_version to silence this")
        if not live:
            probs = [p for p in probs if "NOT confirmed" not in p]
        if probs:
            bad(f"{found['name']}: " + "; ".join(probs))
        else:
            ok(f"{found['name']}: found, manifest {found.get('manifest_id')} v{found.get('version')}, adapter + Config.txt present")
    if live:
        missing = check_python_deps(ecfg, log)
        (bad if missing else ok)(f"python modules missing {missing}" if missing else "python modules for the bots are present")

    n = prof.get("notify") or {}
    if n.get("enabled"):
        keys_ok = False
        try:
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(hub / n.get("smtp_config_rel", ""), encoding="utf-8")
            e = cp["email"]
            keys_ok = all(e.get(k) for k in ("smtp_host", "smtp_user", "smtp_password"))
        except Exception:  # noqa: BLE001
            keys_ok = False
        if keys_ok:
            cc = W.problem_cc(prof)
            ok(f"alert email channel configured (Bot_Report SMTP) -> {W.OWNER_EMAIL}"
               + (f"; problem emails also to {', '.join(cc)}" if cc else " only"))
        elif live and getattr(args, "unattended", False):
            bad("alert email channel (Bot_Report SMTP) is not readable - an unattended run must be able to tell Owner when it fails")
        else:
            warn("alert email channel is not readable - failures would NOT be emailed")
    else:
        warn("main_chain.notify.enabled is false - nobody is emailed")
    if (n.get("sms") or {}).get("enabled"):
        sms_ok, sms_line = SMS.check(ecfg, prof)
        (ok if sms_ok else warn)(sms_line.replace("profiles.weekend.notify.sms.enabled", "main_chain.notify.sms.enabled"))
    else:
        warn("SMS alerts are switched off (main_chain.notify.sms.enabled is not true)")

    ita = ecfg.get("ita") or {}
    covered = bool((prof.get("ita") or {}).get("skip_when_refresh_ita_ok", True))
    ok(f"ITA: the refresh bot's own 'ita' step updates Inception Transaction Auth inside every full refresh (gated: "
       f"refresh_gate.require_ita_step={bool((prof.get('refresh_gate') or {}).get('require_ita_step', True))}). The chain's ITA step "
       f"{'is SKIPPED when that refresh ita step is ok (never applied twice)' if covered else 'runs as well'}; ita.real_write="
       f"{bool(ita.get('real_write'))} ({'REAL WRITE' if ita.get('real_write') else 'test mode'})")
    if ita.get("real_write") and not covered:
        warn("ita.real_write is ON and main_chain.ita.skip_when_refresh_ita_ok is OFF - the chain would apply ITA a SECOND time after the refresh bot")
    xc = ecfg.get("privatecompany2_exclusion") or {}
    ok(f"Auth Inhouse PrivateCompany2 check: quotes on a PrivateCompany2 loan in today's BOB are dropped; more than "
       f"{float(xc.get('max_share_before_stop', 0.05)):.0%} of the rows = the chain stops before Auth Inhouse")
    ok("no PrivateCompany7 upload, no dialer in the daily chain")
    pol = auto_resume_policy(ecfg)
    try:
        _cutoff_dt(pol, now)
        float(pol["wait_minutes"]), int(pol["max_resumes_per_run"]), float(pol["heartbeat_minutes"])
        if pol["enabled"]:
            ok(f"auto-resume ON: a refresh that fails BEFORE pasting anything is repeated after {float(pol['wait_minutes']):g} min, at most "
               f"{int(pol['max_resumes_per_run'])} time(s) per run, not after {pol['stop_resuming_after_hhmm']}; anything else still stops")
        else:
            ok("auto-resume is OFF (auto_resume.enabled is not true) - any failure is a hard stop")
    except Exception as exc:  # noqa: BLE001
        bad(f"auto_resume is not valid ({type(exc).__name__}: {exc})")
    wp = privatecompany3_policy(ecfg)
    ok(f"PrivateCompany3BOB once-a-day rule: {'ON' if wp['enabled'] else 'OFF'}; proactive skip of later same-day PrivateCompany3 exports "
       f"{'ON' if wp['skip_export_when_done_today'] else 'OFF'}")
    if fails:
        raise ChainStop("Pre-flight failed - nothing was refreshed, exported or started: " + " | ".join(fails))
    log.ok("PRE-FLIGHT PASSED")


def refresh_ita_ok(ecfg: dict, since: datetime) -> tuple[bool, str]:
    """Read-only: did the refresh that just ran (status file started at/after `since`) record its own 'ita' step as ok?"""
    rc = ecfg["refresh"]
    sf = Path(rc["bot_dir"]) / rc["status_file"]
    try:
        rs = json.loads(sf.read_text(encoding="utf-8"))
        if datetime.fromisoformat(str(rs.get("started"))) < since.replace(microsecond=0) - _td(5):
            return False, f"{sf.name} is from an older run"
        att = (rs.get("attempt_details") or [{}])[-1]
        ita = next((s for s in att.get("steps") or [] if s.get("step") == "ita"), None)
        if ita and ita.get("status") == "ok":
            return True, f"refresh started {rs.get('started')} recorded 'ita ok' (Inception Transaction Auth updated, then saved by its final Save)"
        return False, f"the refresh bot's 'ita' step is {ita.get('status') if ita else 'missing'}"
    except Exception as exc:  # noqa: BLE001
        return False, f"cannot read {sf.name}: {exc}"


def main_ita(ecfg, prof, log, status, step, run_dir, args, prog, run_id, live: bool, since) -> None:
    """The chain's ITA step before the Auth Inhouse export. Never applied twice: when the refresh just before it already ran the refresh
    bot's own 'ita' step ok, it is skipped as covered. Otherwise ita_update.py runs - TEST MODE unless ita.real_write is true AND the run
    is live (a practice run always passes --dry-run to it)."""
    sid = f"{step['id']}_ita"
    if prog.done(step["id"], "ita_done"):
        log.ok("Inception Trans Auth update SKIPPED - already done earlier today (resume)")
        status.set(status.add(sid, "Inception Trans Auth update"), "skipped", "already done earlier today (resume)")
        return
    if getattr(args, "skip_refresh", False):
        log.info("Inception Trans Auth update SKIPPED (--skip-refresh practice test: it would attach to Excel)")
        status.set(status.add(sid, "Inception Trans Auth update"), "skipped", "--skip-refresh practice test")
        return
    covered, why = refresh_ita_ok(ecfg, since) if since else (False, "no refresh ran right before this step")
    if covered and (prof.get("ita") or {}).get("skip_when_refresh_ita_ok", True):
        log.ok(f"Inception Trans Auth update SKIPPED - covered by the refresh bot's own 'ita' step ({why}). Not applied twice.")
        status.set(status.add(sid, "Inception Trans Auth update"), "skipped", "covered by the refresh's own 'ita' step - not applied twice")
        return
    _W().guarded_controls(log, status, f"before Inception Trans Auth update ({step['label']})", args, prof)

    class _A:
        pass
    a = _A()
    a.dry_run = not live
    a.ita_from = getattr(args, "ita_from", "") or ""
    a.override_lock = bool(getattr(args, "override_lock", False))
    log.info(f"Refresh 'ita' not confirmed ({why}) - running the chain's own ITA step")
    run_ita(ecfg, log, status, step, run_dir, a)
    prog.mark(step["id"], "ita_done", run_id)


def main_export_gate(prof: dict, step: dict, export: dict, log: "ChainLog", status: "ChainStatus", run_id: str) -> None:
    """Input check on the CSV the bot will read (weekend export gate + the weekday PrivateCompany2-loan rule): row range and reject share = STOP,
    drift = WARNING. Rejects whose reason starts with an ignore_reject_reason_prefixes entry ('PrivateCompany2 loan' on Auth Inhouse) belong to
    the separate PrivateCompany2 5% check and are left out of the reject share."""
    W = _W()
    ic = (prof.get("input_checks") or {}).get(step["id"])
    rows, rej = int(export["rows"]), int(export["rejected"])
    est = W._step(status, f"{step['id']}_export")
    reasons, nf, ids = W.reject_breakdown((est or {}).get("rejected_csv"))
    pc2 = sum(v for k, v in reasons.items() if k.startswith("PrivateCompany2 loan"))
    if est is not None:
        est["nf"], est["reasons"], est["privatecompany2_hits"] = nf, reasons, pc2
        status.save()
    if not isinstance(ic, dict):
        log.warn(f"no input_checks entry for '{step['id']}' - only the row checks ran")
        return
    share_rej = None
    pref = ic.get("ignore_reject_reason_prefixes") or []
    if pref and rej:
        share_rej = T.nonprivatecompany2_rejects((est or {}).get("rejected_csv"), list(pref))
    csv_p = export.get("csv")
    last = T.load_last_good(STATE_DIR, EXPORT_DIR, step, exclude_dir=Path(str(csv_p)).parent if csv_p else None)
    problems, warnings, share = T.evaluate(ic, rows, rej, last["rows"] if last else None, share_rej)
    log.info(f"Input check '{step['sheet']}': {rows:,} rows ready for the bot (limits {int(ic.get('min_rows', 1)):,}-{int(ic.get('max_rows') or 0):,}), "
             f"{rej:,} rejected" + (f" ({share_rej:,} counted toward the stop, {pc2:,} PrivateCompany2 loans handled by the 5% check)" if share_rej is not None else "")
             + f", reject share {share:.2%}; NF rows {nf}" + (f"; reasons {reasons}" if reasons else "")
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
        raise ChainStop(f"Input check failed for '{step['sheet']}': " + "; ".join(problems) + " - nothing sent to the bot")
    T.save_last_good(STATE_DIR, step, rows, run_id, datetime.now().isoformat(timespec="seconds"))
    log.ok(f"Input check passed for '{step['sheet']}'")


# ---- 2026-11-24 Owner: snapshot-style emails (snapshot_email.py). The old plain text stays underneath as "full detail".
def _snapshot(fallback_subject: str, fallback_body: str, build, attachments=()) -> tuple[str, str]:
    """(subject, body) for weekend.notify. build(SE) -> (subject, html, text). Any failure -> the old subject/body unchanged."""
    try:
        import snapshot_email as SE
        subj, html, text = build(SE)
        return subj, _W().rich(text + "\n\n----- full detail -----\n" + fallback_body, html, attachments)
    except Exception:  # noqa: BLE001 - formatting must never cost an alert
        return fallback_subject, fallback_body


# ---- texts (main chain wording; the weekend's own texts are untouched)
def _mtxt(s: str) -> str:
    return (str(s).replace("PC2 weekend chain", "PC2 Cron Chain").replace("PC2 weekend WATCHDOG", "PC2 Cron Chain WATCHDOG")
            .replace("PC2 weekend:", "PC2 chain:"))


def msg_main_started(day: str, steps: list[dict], modes: dict) -> str:
    names = ", ".join(("refresh, " if s.get("refresh_before", True) else "") + (s.get("name") or s["id"]) for s in steps)
    prac = [s.get("name") or s["id"] for s in steps if not modes.get(s["id"], (True,))[0]]
    return f"PC2 Cron Chain STARTED {day}. {names}." + (f" PRACTICE only: {', '.join(prac)}." if prac and any(m[0] for m in modes.values()) else "")


class MainSms:
    """sms_notify.SmsNotifier with the main chain's wording (same rules: live only, once per key, never raises)."""

    def __init__(self, ecfg, prof, log, live):
        self.n = _SMS().SmsNotifier(ecfg, prof, log, live)

    def send(self, event, text, key=None):
        return self.n.send(event, _mtxt(text), key=key)

    def retry_events(self, status) -> None:
        try:
            ar = (status.data.get("auto_resume") or {})
            used, mx = int(ar.get("used") or 0), int(ar.get("max") or 0)
            if used and any(e.get("kind") == "resume" for e in ar.get("events") or []):
                wait = (self.n.prof.get("auto_resume") or {}).get("wait_minutes", 20)
                self.send("retry_wait", f"PC2 Cron Chain: a refresh failed before pasting anything. Automatic retry {used} of {mx} "
                                        f"in {float(wait):g} min. Nothing was pasted.", key=f"retry_wait:{used}")
        except BaseException:  # noqa: BLE001
            pass


_WH_REPL = [("WHAT HAPPENED - PC2 CRON CHAIN, WEEKEND PROFILE", "WHAT HAPPENED - PC2 CRON CHAIN (MAIN CHAIN, all three crons)"),
            ("THE TWO BOTS", "THE THREE CRONS"),
            ("(this profile has neither)", "(the daily chain has neither)"),
            ("run_weekend.bat (LIVE if the switches are on) - or run_weekend_practice.bat to rehearse",
             "run_chain.bat (LIVE if the switches are on) - or press Start Chain in the panel while it shows PRACTICE to rehearse"),
            ("exports\\<run>_weekend\\WEEKEND_REPORT.txt", "exports\\<run>\\CHAIN_REPORT.txt"),
            ("config.json -> profiles.weekend.input_checks", "config.json -> input_checks"),
            ("the three real_start switches in config.json -> profiles.weekend must be flipped (Owner decides)",
             "real_start (top of config.json), bots.<id>.real_start and main_chain.steps.<step>.real_start must be ON (Owner decides)"),
            ("py -3 weekend.py --reset-test-lock --dry-run", "py -3 chain.py --reset-test-lock --dry-run"),
            ("'PC2 Cron Chain Weekend' task", "'PC2 Cron Chain' task"),
            ("No weekend run started", "No main chain run started"),
            ("run_weekend.bat", "run_chain.bat"),
            ("panel button 'Weekend Chain' or run_chain.bat", "panel button 'Start Chain' or run_chain.bat"),
            ("the weekend chain", "the chain"), ("The weekend chain", "The chain"), ("weekend refresh", "chain refresh")]


def build_main_what_happened(data: dict, prof: dict, **kw) -> str:
    text = _S().build_what_happened(data, prof, **kw)
    for a, b in _WH_REPL:
        text = text.replace(a, b)
    xo = (data.get("excel_autoopen") or {}).get("line")
    if xo:   # 2026-10-23 auto-open: say plainly whether Test PC2 was open, opened by the chain, or could not be opened
        cut = text.find("\n\n")
        add = "\n\nTEST PC2 IN EXCEL\n  " + xo
        text = (text[:cut] + add + text[cut:]) if cut > 0 else (text + add + "\n")
    prac = [s for s in data.get("steps") or [] if s["id"].endswith("_start") and s.get("status") == "dry" and not (data.get("flags") or {}).get("dry_run")
            and not s["id"].startswith(E2_ID)]   # E2 practice is reported in its own section, not as a cron
    if prac:
        text = text.replace("\nTHE THREE CRONS\n", "\nTHE THREE CRONS\n  (PARTIAL LIVE: " + ", ".join(s["label"] for s in prac)
                            + " ran in PRACTICE because its own step switch is off - nothing was paid on that list)\n", 1)
    return text


def build_main_report(data: dict, prof: dict, live: bool) -> str:
    W = _W()
    by = {s["id"]: s for s in data.get("steps") or []}
    day = datetime.fromisoformat(data["started"]) if data.get("started") else datetime.now()
    out = [f"PC2 CRON CHAIN - MAIN (all three crons) - {day:%a %m/%d/%Y} - {data.get('result')}",
           f"Mode: {'LIVE' if live else 'PRACTICE (nothing was started)'}   Run {data.get('run_id')}   "
           f"{str(data.get('started'))[11:19]} -> {str(data.get('finished') or '')[11:19] or 'still running'}",
           f"Host: {os.environ.get('COMPUTERNAME', '')}   Log: {data.get('log')}"]
    if (data.get("excel_autoopen") or {}).get("line"):
        out.append(f"Test PC2 in Excel: {data['excel_autoopen']['line']}")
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
        out += ["", f"STEP {n}: {step['label']}" + ("" if not live or step.get("real_start") else "   [PRACTICE - step switch off]")]
        r, it, e, w, s = (by.get(f"{sid}_refresh"), by.get(f"{sid}_ita"), by.get(f"{sid}_export"), by.get(f"{sid}_wait"), by.get(f"{sid}_start"))
        nb, sw = by.get(f"{sid}_not_before"), by.get(f"{sid}_sdir_wait")
        if nb:
            out.append(f"  Hold    : {nb['status']}  {W._secs(nb)}  {nb.get('detail', '')}")
        if sw:
            out.append(f"  SDIR    : {sw['status']}  {W._secs(sw)}  {sw.get('detail', '')}")
        if r:
            out.append(f"  Refresh : {r['status']}  {W._secs(r)}  {r.get('detail', '')}")
            if r.get("privatecompany3_skipped"):
                out.append(f"            PrivateCompany3BOB NOT refreshed in this run: already updated today at {str(r['privatecompany3_skipped'].get('at'))[11:16]}")
        elif step.get("refresh_before", True):
            out.append("  Refresh : not reached")
        if it:
            out.append(f"  ITA     : {it['status']}  {it.get('detail', '')}")
        if e:
            out.append(f"  Export  : {e['status']}  {e.get('rows', 0):,} rows ready, {e.get('rejected', 0):,} rejected, {e.get('nf', 0)} NF"
                       + (f", {e.get('privatecompany2_hits')} PrivateCompany2 loans dropped" if e.get("privatecompany2_hits") else "") + f"   [{e.get('sheet_actual') or step.get('sheet')}]")
            for k, lab in (("reasons", "reasons"), ("warning", "WARNING"), ("csv", "file"), ("rejected_csv", "rejected")):
                if e.get(k):
                    out.append(f"            {lab}: {e[k]}")
        else:
            out.append("  Export  : not reached")
        if w:
            counters = (w.get("result") or {}).get("counters") if isinstance(w.get("result"), dict) else None
            out.append(f"  Bot     : {w['status']}  {W._secs(w)}  {w.get('detail', '')}")
            if counters:
                out.append(f"            counts: {json.dumps(counters)}")
        elif s:
            out.append(f"  Bot     : {s['status']}  {s.get('detail', '')}")
        else:
            out.append("  Bot     : not reached")
    out += e2_report_lines(data)
    saved = [s for s in data.get("steps") or [] if s["id"].endswith("_refresh") and s.get("saved_at")]
    e2_saved = next((s for s in data.get("steps") or [] if s["id"] == f"{E2_ID}_save" and s.get("saved_at")), None)
    tail = workbook_report_tail(data)
    if e2_saved:
        out += ["", f"Workbook: saved after E2 (PrivateCompany2 Mail-In) at {str(e2_saved['saved_at'])[11:19]}{tail}."]
    elif saved:
        out += ["", f"Workbook: saved by the last refresh at {str(saved[-1]['saved_at'])[11:19]}{tail}."]
    out += ["", "Nothing was uploaded to the dialer; no dialer ran."]
    return "\n".join(out)


def main_failure_body(data: dict, report: str) -> str:
    used = int((data.get("auto_resume") or {}).get("used") or 0)
    retried = ("Nothing was retried." if not used else
               f"It had automatically resumed a refresh {used} time(s) first (listed in the report below); nothing else was retried and no bot was restarted.")
    note = ("State is kept: the log, exports and progress files are untouched. Finished crons are skipped on the next run. A cron that was "
            "started but did not finish is NOT restarted automatically - check its results first. To resume: fix the cause, then run "
            "'run_chain.bat' (or the panel's Start Chain) again. A bot that was left running (timeout) is still running - leave it or stop it yourself.")
    return (f"The PC2 Cron Chain stopped. {retried}\n\nFailed at: {_W().failed_step_label(data)}\nReason: {data.get('error') or data.get('result')}\n"
            f"Time: {datetime.now():%m/%d/%Y %I:%M %p} CT   Machine: {os.environ.get('COMPUTERNAME', '')}\n\n{note}\n\n----- run report -----\n{report}\n")


def main_incomplete_body(data: dict, report: str) -> str:
    return _W().incomplete_body(data, report).replace("the weekend PC2 chain ended", "the PC2 Cron Chain ended")


# ---- one step
def run_main_step(ecfg, prof, log, status, step, i, n, prog, run_dir, args, live, run_id, on_event=None, sms=None) -> None:
    W = _W()
    W.guarded_controls(log, status, f"before step {i}/{n}", args, prof)
    log.step(f"STEP {i}/{n}: {step['label']}")
    t0 = time.time()
    name = step.get("name") or step["id"]
    real, why_practice = step_mode(ecfg, step, live)
    if live and not real:
        log.warn(f"{name}: PRACTICE inside a live run ({why_practice}) - its list is refreshed, exported and checked, the bot is NOT started")
    # 2026-10-23 review fix #8: a resumed run that will refuse this step anyway refuses BEFORE its ~18-min refresh + Save, not after
    if (real or not live) and prog.done(step["id"], "bot_started") and not (getattr(args, "override_lock", False) and is_owner()):
        raise ChainStop(
            f"{step['label']} was already STARTED earlier today (run {prog.data[step['id']]['bot_started']['run_id']}) and did not finish "
            f"cleanly. The chain never restarts a bot by itself. Look at that run's results, then either leave it or run again with "
            f"--override-lock (Owner only). (Stopped before refreshing - nothing was changed.)")
    wait_auth_cron_not_before(ecfg, prof, log, status, step, i, n,
                              controls=lambda where: W.guarded_controls(log, status, where, args, prof),
                              on_event=on_event)
    since = None
    if step.get("refresh_before", True):
        t_ref = datetime.now()
        rid = f"{step['id']}_refresh"
        run_refresh_resilient(ecfg, log, status, rid, f"Refresh Test PC2 before {step['label']}", bool(getattr(args, "skip_refresh", False)),
                              controls=lambda where: W.guarded_controls(log, status, where, args, prof),
                              bot_started=prog.done(step["id"], "bot_started"), on_event=on_event)
        if not getattr(args, "skip_refresh", False):
            W.refresh_data_gate(ecfg, prof, log, status, rid, t_ref)
            since = t_ref
            if sms:
                sms.send("refresh_done", f"PC2 chain: refresh {i} of {n} done (before {name}).", key=f"refresh_done:{step['id']}")
    else:
        log.info("No refresh before this step (by design): exporting from the workbook as it is right now")
    if step.get("ita_update_before_export"):
        main_ita(ecfg, prof, log, status, step, run_dir, args, prog, run_id, live, since)
    W.guarded_controls(log, status, f"step {i}/{n} before export", args, prof)
    try:
        export = export_sheet(ecfg, log, status, step, run_dir)     # Auth Inhouse: the PrivateCompany2-loan 5% stop is raised in here
    except ChainStop as exc:
        est = W._step(status, f"{step['id']}_export")
        if est is not None and est.get("status") in ("running", "pending"):
            status.set(est, "fail", str(exc)[:300])
        raise
    side = e2_side_exports_for(ecfg, step)    # 2026-10-26 E2: 'Auth Cron' C:F (Loan Id) read-only, same refresh + moment; never stops the cron
    if side:
        run_side_exports(ecfg, log, status, step, run_dir, export, side)
    main_export_gate(prof, step, export, log, status, run_id)
    W.guarded_controls(log, status, f"step {i}/{n} before bot start", args, prof)
    counts_as_run = real or not live      # a practice step inside a live run is never recorded as started/finished for the live lock
    if counts_as_run and prog.done(step["id"], "bot_started"):
        if getattr(args, "override_lock", False) and is_owner():
            log.warn(f"{step['label']}: started earlier today and did not finish - starting it AGAIN because Owner passed --override-lock")
        else:
            raise ChainStop(
                f"{step['label']} was already STARTED earlier today (run {prog.data[step['id']]['bot_started']['run_id']}) and did not finish "
                f"cleanly. The chain never restarts a bot by itself. Look at that run's results, then either leave it or run again with "
                f"--override-lock (Owner only).")
    if sms:
        if real or not live:
            sms.send("bot_started", f"PC2 chain: {name} STARTING with {export.get('rows'):,} loans.", key=f"bot_started:{step['id']}")
        else:
            sms.send("bot_started", f"PC2 chain: {name} PRACTICE only (its switch is off) - would start with {export.get('rows'):,} loans.",
                     key=f"bot_started:{step['id']}")
    t_bot = time.time()
    # 2026-10-23 review fix #7: 'bot_started' is recorded by run_bot right before the launch (after every pre-start check)
    run_bot(ecfg, log, status, step, export, run_dir, dry_flag=not real, practice_reason=None if real else why_practice,
            on_launch=(lambda: prog.mark(step["id"], "bot_started", run_id)) if counts_as_run else None)
    inc = next((x for x in (status.data.get("incomplete") or []) if x.get("step_id") == step["id"]), None)
    if not inc and counts_as_run:
        prog.mark(step["id"], "bot_done", run_id)
    if sms and real:
        counters = ((W._step(status, f"{step['id']}_wait") or {}).get("result") or {}).get("counters")
        S = _SMS()
        if inc:
            sms.send("bot_finished", S.msg_bot_incomplete(name, inc, _hms(time.time() - t_bot)), key=f"bot_finished:{step['id']}")
        else:
            sms.send("bot_finished", S.msg_bot_finished(name, export.get("rows"), _hms(time.time() - t_bot), counters), key=f"bot_finished:{step['id']}")
    if inc:
        log.warn(f"STEP {i}/{n} done in {_hms(time.time() - t0)} but INCOMPLETE: {step['label']} - {inc.get('text')}")
    else:
        log.ok(f"STEP {i}/{n} done in {_hms(time.time() - t0)}: {step['label']}" + ("" if real or not live else " (practice)"))


# ---- the run
# ----------------------------------------------------------------------------- S.D.I.R / Clark Kent / Notes gate (2026-10-22, Owner)
# The 5:05 AM scheduled run waits while Clark Kent (a Remove Processed Payments Bot process, e.g. run by hand from Command Center)
# or the Notes Scraper (02:00-04:55) is active: Clark Kent's finish step runs Command Center's chromedriver cleanup, which closes
# every bot browser on the PC (procwatch.py: on 10/17 it killed Auth Cron's 12 browsers). 2026-10-22 (Owner: S.D.I.R "just needs to
# be a safety feature"): the chain NO LONGER waits for S.D.I.R itself (no sdir.lock / sdir.py / sdir_ck_launch.py check) - S.D.I.R
# keeps its 8:00 AM start and waits for the chain instead, so the two can never wait on each other. READ-ONLY: it looks at a lock
# file and the process list, waits, and NEVER stops, kills or closes anything.
SDIR_GATE_PATTERNS = (r"\\Remove Processed Payments Bot\\", r"notes_scraper\.py")


def _gate_json(p: Path) -> dict:
    try:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def sdir_gate_paths(prof: dict) -> dict:
    # 2026-10-22: no S.D.I.R lock here any more - the chain does not wait for S.D.I.R (S.D.I.R waits for the chain).
    return {"notes_lock": Path(prof.get("notes_lock_path") or Path(os.environ.get("NOTES_HOME") or r"C:\NotesScraper") / "run.lock")}


def sdir_gate_processes(log=None) -> list[str] | None:
    """'pid name' of running Clark Kent (Remove Processed Payments Bot folder) / Notes Scraper processes (read-only).
    None = could not check (the gate then keeps waiting, as if they were running). No native fallback: Clark Kent runs inside
    Command Center.exe, which is always open, so only the command line can tell."""
    rx = "|".join(SDIR_GATE_PATTERNS)
    # 2026-10-23 harden: '$_.ProcessId -ne $PID' - this query's own PowerShell has the pattern text in ITS command line and matched
    # itself (live check 10/23 1:50 PM: 'running: <pid> powershell.exe' with nothing running), so every scheduled run would have
    # waited the full wait_for_sdir_max_min (90 min) and then started with an ALERT. (Before 10/23 a hung/failed query hid this.)
    script = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.ProcessId -ne $PID -and $_.CommandLine -match '{rx}' }} | "
              "ForEach-Object { \"$($_.ProcessId) $($_.Name)\" }")
    me = str(os.getpid())
    lines = probe_retry(lambda: ps_lines(script), "Clark Kent / Notes", None, log)
    return None if lines is None else [ln for ln in lines if ln.split()[0] != me]


def sdir_gate_activity(prof: dict) -> list[str]:
    """The reasons Clark Kent / the Notes Scraper look active right now ([] = clear). S.D.I.R itself is not checked (2026-10-22)."""
    why: list[str] = []
    for label, p in (("Notes Scraper lock", sdir_gate_paths(prof)["notes_lock"]),):   # 2026-10-22: the S.D.I.R lock is no longer checked
        pid = int(_gate_json(p).get("pid") or 0) if p.exists() else 0
        if pid and pid != os.getpid() and pid_alive(pid):
            why.append(f"{label} held by live pid {pid}")
    procs = sdir_gate_processes()
    if procs is None:
        why.append("could not check whether Clark Kent / the Notes Scraper are running (process check did not answer)")
    elif procs:
        why.append("running: " + ", ".join(procs[:6]) + (f" (+{len(procs) - 6} more)" if len(procs) > 6 else ""))
    return why


def wait_for_sdir(log: "ChainLog", prof: dict, probe=None, sleep=time.sleep, clock=time.time) -> dict:
    """Scheduled runs only. Waits (checking every main_chain.wait_for_sdir_poll_seconds, default 60) while Clark Kent or the
    Notes Scraper is active, at most main_chain.wait_for_sdir_max_min (default 90) minutes; then the chain starts anyway and logs an
    ALERT. 0 = no gate. Returns a small record for the status file."""
    probe = probe or (lambda: sdir_gate_activity(prof))
    max_min = float(prof.get("wait_for_sdir_max_min", 90))
    poll = max(1.0, float(prof.get("wait_for_sdir_poll_seconds", 60)))
    rec = {"checked": datetime.now().isoformat(timespec="seconds"), "waited_min": 0.0, "result": "clear", "why": []}
    if max_min <= 0:
        rec["result"] = "off"
        log.info("Clark Kent / Notes gate: off (main_chain.wait_for_sdir_max_min = 0)")
        return rec
    t0 = clock()
    why = probe()
    if not why:
        log.ok("Clark Kent / Notes gate: Clark Kent and the Notes Scraper are not running - starting")
        return rec
    log.warn(f"Clark Kent / Notes gate: waiting - {'; '.join(why)}. Checking every {poll:g}s for up to {max_min:g} min. Nothing is stopped or closed.")
    end = t0 + max_min * 60
    while why and clock() < end:
        sleep(max(1.0, min(poll, end - clock())))
        why = probe()
    rec["waited_min"] = round((clock() - t0) / 60, 1)
    if why:
        rec.update(result="timeout", why=why)
        log.warn(f"ALERT Clark Kent / Notes gate: still active after {max_min:g} min ({'; '.join(why)}) - the chain starts ANYWAY. "
                 f"Clark Kent's finish can close this run's bot browsers - check the run.")
    else:
        log.ok(f"Clark Kent / Notes gate: clear after {rec['waited_min']:g} min - starting")
    return rec


# ----------------------------------------------------------------------------- Auth Cron 9:00 hold + SDIR overlap (2026-11-23, Owner)
# Auth Cron (not PrivateCompany2, not Auth Inhouse) does not start before not_before_hhmm (09:00 local). During the hold the
# chain sets chain.running.sdir_ok so S.D.I.R can start (its chain_activity treats that as clear). After 09:00 the
# chain waits while SDIR / Clark Kent is still live, at most main_chain.auth_cron_wait_for_sdir_max_min (90). If
# Clark Kent is still running at the cap, Auth Cron is NOT started (ALERT + ChainStop). A stale sdir.lock without a
# live pid is ignored. Heartbeats every 5 min (log + status) so the watchdog does not call the wait STALLED.
# Stop / Pause / Skip from the panel still apply. The 5:05 start-of-chain wait_for_sdir gate is unchanged.
HOLD_HEARTBEAT_MINUTES = 5.0
HOLD_POLL_SECONDS = RESUME_POLL_SECONDS
SDIR_AFTER_HOLD_POLL = 60.0
SDIR_DIR_DEFAULT = ROOT.parent / "S.D.I.R"
CK_CMD_RX = re.compile(r"(?i)\\Remove Processed Payments Bot\\")
SDIR_PY_RX = re.compile(r'(?i)(^|[\s"\\/])sdir\.py(?=["\s]|$)')


def parse_hhmm(raw) -> tuple[int, int] | None:
    s = str(raw or "").strip()
    if not s or ":" not in s:
        return None
    try:
        hh, mm = (int(x) for x in s.split(":", 1))
    except ValueError:
        return None
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh, mm
    return None


def today_at_hhmm(hhmm: str, now: datetime) -> datetime:
    parsed = parse_hhmm(hhmm)
    if not parsed:
        raise ValueError(f"invalid hhmm: {hhmm!r}")
    hh, mm = parsed
    return now.replace(hour=hh, minute=mm, second=0, microsecond=0)


def update_running_sdir_ok(ok: bool) -> None:
    """Set or clear sdir_ok on chain.running without dropping pid / run_id / started. No-op if the file is missing."""
    if not RUNNING_FILE.exists():
        return
    info = read_state_json(RUNNING_FILE, "chain.running") or {}
    if ok:
        info["sdir_ok"] = True
        if not info.get("sdir_ok_since"):
            info["sdir_ok_since"] = _now()
    else:
        info.pop("sdir_ok", None)
        info.pop("sdir_ok_since", None)
    write_state_json(RUNNING_FILE, info)


# 2026-11-23 7:16 PM (Owner "Fix it so that the 0 pay sends"): the 8:35 AM 0 Pay auto-send (auto_LIST_ID_A.py) may run
# its own Test PC2 refresh + export + email while the chain sits IDLE in the Auth Cron 09:00 CLOCK hold (PrivateCompany2 and Auth
# Inhouse are already done, nothing in the chain touches Test PC2 until Auth Cron's refresh). Handshake:
#   chain: sets chain.running.dialer_auto_ok for the clock part of the hold only; at 09:00 it CLEARS the flag FIRST and
#          only then looks for state\dialer_auto.running (and keeps waiting, same 90-min cap as SDIR, while it is live);
#   auto job: writes state\dialer_auto.running FIRST, then re-reads dialer_auto_ok; if the flag is gone it backs off.
# So one side always sees the other. Nothing is stopped or killed; chain.running stays owned by the chain.
def dialer_auto_lock_path() -> Path:
    return RUNNING_FILE.with_name("dialer_auto.running")


def update_running_dialer_ok(ok: bool) -> None:
    """Set or clear dialer_auto_ok on chain.running (keeps pid / run_id / sdir_ok). No-op if the file is missing."""
    if not RUNNING_FILE.exists():
        return
    info = read_state_json(RUNNING_FILE, "chain.running") or {}
    if ok:
        info["dialer_auto_ok"] = True
        if not info.get("dialer_auto_ok_since"):
            info["dialer_auto_ok_since"] = _now()
    else:
        if "dialer_auto_ok" not in info and "dialer_auto_ok_since" not in info:
            return
        info.pop("dialer_auto_ok", None)
        info.pop("dialer_auto_ok_since", None)
    write_state_json(RUNNING_FILE, info)


def dialer_auto_activity() -> list[str]:
    """Reasons the 0 Pay auto-send is still working on Test PC2 ([] = clear). A dialer_auto.running whose pid is not
    alive is ignored (stale). A file that cannot be read is treated as live for this poll (it is mid-write)."""
    p = dialer_auto_lock_path()
    if not p.exists():
        return []
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
    except Exception:  # noqa: BLE001
        return [f"{p.name} exists but cannot be read yet - treating the dialer auto-send as live"]
    if pid and pid != os.getpid() and pid_alive(pid):
        return [f"{info.get('dialer_label') or 'Dialer'} auto-send is refreshing / exporting Test PC2 "
                f"(pid {pid}, run {info.get('run_id') or '?'})"]
    return []


def _hold_activity(prof, log, sdir_probe) -> list[str]:
    """After the 09:00 clock hold: SDIR / Clark Kent reasons + a live 0 Pay auto-send (dialer_auto.running)."""
    return list(auth_cron_sdir_activity(prof, log, probe=sdir_probe)) + dialer_auto_activity()


def sdir_lock_path(prof: dict | None = None) -> Path:
    raw = str((prof or {}).get("sdir_dir") or "").strip()
    root = Path(raw) if raw else SDIR_DIR_DEFAULT
    return root / "state" / "sdir.lock"


def _auth_cron_sdir_processes(log=None) -> list[tuple[str, str, str]] | None:
    """[(pid, name, cmd)] for SDIR / Clark Kent processes. None = could not check. Read-only; never kills anything.
    Filters out this process and the probe's own PowerShell (10/23 self-match bug)."""
    rx = r"\\Remove Processed Payments Bot\\|sdir\\.py"
    script = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.ProcessId -ne $PID -and $_.CommandLine -match '{rx}' }} | "
              "ForEach-Object { [string]$_.ProcessId + [char]9 + [string]$_.Name + [char]9 + [string]$_.CommandLine }")
    me = str(os.getpid())
    lines = probe_retry(lambda: ps_lines(script), "SDIR / Clark Kent", None, log)
    if lines is None:
        return None
    out = []
    for ln in lines:
        pid, _, rest = ln.partition("\t")
        if not pid.isdigit() or pid == me:
            continue
        name, _, cmd = rest.partition("\t")
        out.append((pid, name.strip(), cmd))
    return out


def auth_cron_sdir_activity(prof: dict | None = None, log=None, probe=None) -> list[str]:
    """Reasons SDIR or Clark Kent look active ([] = clear). A stale sdir.lock (no live pid) is ignored."""
    if probe is not None:
        return list(probe() or [])
    why: list[str] = []
    lock = sdir_lock_path(prof)
    if lock.exists():
        try:
            pid = int(_gate_json(lock).get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid and pid != os.getpid() and pid_alive(pid):
            why.append(f"sdir.lock held by live pid {pid}")
    procs = _auth_cron_sdir_processes(log)
    if procs is None:
        why.append("could not check whether SDIR / Clark Kent are running (process check did not answer)")
    else:
        ck, sp = [], []
        for pid, name, cmd in procs:
            if CK_CMD_RX.search(cmd or ""):
                ck.append(f"{pid} {name}")
            elif SDIR_PY_RX.search(cmd or ""):
                sp.append(f"{pid} {name}")
        if ck:
            why.append("Clark Kent (Remove Processed Payments Bot) running: " + ", ".join(ck[:6])
                       + (f" (+{len(ck) - 6} more)" if len(ck) > 6 else ""))
        if sp:
            why.append("sdir.py running: " + ", ".join(sp[:6])
                       + (f" (+{len(sp) - 6} more)" if len(sp) > 6 else ""))
    return why


def sdir_ck_is_live(why: list[str]) -> bool:
    """True when Clark Kent is running, or we could not check (fail closed)."""
    text = " ".join(why)
    return ("Remove Processed Payments Bot" in text) or ("could not check" in text)


def _hold_plan_step(status: "ChainStatus", sid: str, label: str) -> dict:
    have = next((s for s in status.data.get("steps") or [] if s.get("id") == sid), None)
    return have if have is not None else status.add(sid, label)


def _set_not_before_wait(status: "ChainStatus", step_id: str, since: datetime, until: datetime, reason: str, phase: str) -> None:
    status.data["not_before_wait"] = {
        "step": step_id, "since": since.isoformat(timespec="seconds"),
        "until": until.isoformat(timespec="seconds"), "reason": reason, "phase": phase,
    }
    status.save()


def _clear_not_before_wait(status: "ChainStatus") -> None:
    status.data["not_before_wait"] = None
    status.save()


def _hold_loop(log: "ChainLog", status: "ChainStatus", controls, until: datetime, beat_text_fn, poll: float,
               now_fn, sleep_fn, should_stop=None) -> datetime:
    """Sleep until `until` (or should_stop()), calling controls + 5-min heartbeats. Returns last now."""
    last_beat = now_fn()
    while True:
        now = now_fn()
        if now >= until:
            return now
        if should_stop is not None and should_stop():
            return now
        if controls:
            controls()
        if (now - last_beat).total_seconds() >= HOLD_HEARTBEAT_MINUTES * 60:
            last_beat = now
            left = max(0.0, (until - now).total_seconds() / 60)
            log.info(beat_text_fn(left, now))
            status.save()
        remain = (until - now_fn()).total_seconds()
        sleep_fn(max(0.2, min(float(poll), max(0.2, remain))))


def _wait_sdir_after_hold(prof, log, status, step, st_sw, controls, on_event,
                          now_fn, sleep_fn, sdir_probe, poll) -> dict:
    """After 09:00, wait while SDIR / Clark Kent (or the 0 Pay auto-send, 2026-11-23) is live. Keep sdir_ok so SDIR can still finish."""
    name = step.get("name") or step.get("label") or step["id"]
    try:
        max_min = float((prof or {}).get("auth_cron_wait_for_sdir_max_min") if (prof or {}).get("auth_cron_wait_for_sdir_max_min") is not None else 90)
    except (TypeError, ValueError):
        max_min = 90.0
    out = {"sdir_result": "clear", "sdir_waited_min": 0.0, "sdir_why": []}
    if max_min <= 0:
        status.set(st_sw, "skipped", "auth_cron_wait_for_sdir_max_min is 0")
        out["sdir_result"] = "off"
        return out
    why = _hold_activity(prof, log, sdir_probe)
    if not why:
        log.ok(f"{step['id']}: SDIR / Clark Kent are not running - starting {name}")
        status.set(st_sw, "pass", "SDIR / Clark Kent not running")
        return out
    t0 = now_fn()
    until = t0 + timedelta(minutes=max_min)
    out["sdir_why"] = list(why)
    update_running_sdir_ok(True)
    _set_not_before_wait(status, step["id"], t0, until, f"waiting for SDIR / Clark Kent before {name}", "sdir")
    status.set(st_sw, "running", f"waiting: {'; '.join(why)}"[:300])
    status.data["now"] = f"Waiting for SDIR / Clark Kent to finish before {name} (up to {max_min:g} min)"
    status.save()
    log.warn(f"{step['id']}: {name} is ready but SDIR / Clark Kent are still running ({'; '.join(why)}) - "
             f"waiting up to {max_min:g} min so Auth Cron does not start on top of them. Nothing is stopped.")
    if on_event:
        on_event()

    def beat(left, _now):
        cur = _hold_activity(prof, log, sdir_probe)
        status.data["now"] = f"Waiting for SDIR / Clark Kent before {name} ({left:.0f} min left of {max_min:g})"
        return (f"Still waiting for SDIR / Clark Kent before {name}: {left:.0f} min left "
                f"({'; '.join(cur) or 'still checking'})")

    def ctl():
        if controls:
            controls(f"waiting for SDIR / Clark Kent before {name}")

    _hold_loop(log, status, ctl, until, beat, poll, now_fn, sleep_fn,
               should_stop=lambda: not _hold_activity(prof, log, sdir_probe))
    waited = (now_fn() - t0).total_seconds() / 60
    out["sdir_waited_min"] = round(waited, 1)
    why = _hold_activity(prof, log, sdir_probe)
    out["sdir_why"] = list(why)
    if not why:
        out["sdir_result"] = "waited"
        status.set(st_sw, "pass", f"clear after {out['sdir_waited_min']:g} min")
        log.ok(f"{step['id']}: SDIR / Clark Kent finished after {out['sdir_waited_min']:g} min - starting {name}")
        return out
    if sdir_ck_is_live(why):
        msg = (f"ALERT: SDIR / Clark Kent still running after {max_min:g} min ({'; '.join(why)}) - "
               f"{name} was NOT started so it cannot overlap Clark Kent (the 10/17 cleanup risk). "
               f"Fix or let SDIR finish, then run the chain again; PrivateCompany2 and Auth Inhouse already finished today are kept.")
        status.set(st_sw, "fail", msg[:300])
        log.fail(msg)
        raise ChainStop(msg)
    out["sdir_result"] = "timeout_no_ck"
    detail = (f"still active after {max_min:g} min but Clark Kent is not running ({'; '.join(why)}) - "
              f"starting {name}; SDIR will re-check before launching Clark Kent")
    status.set(st_sw, "pass", detail[:300])
    log.warn(f"ALERT {step['id']}: {detail}")
    return out


def wait_auth_cron_not_before(ecfg, prof, log, status, step, i, n, controls, on_event=None,
                              now_fn=None, sleep_fn=None, sdir_probe=None) -> dict:
    """Clock hold until step.not_before_hhmm, then wait for SDIR/CK. No-op when the key is missing.
    Under unittest/pytest (and no injected clock) the wait is skipped so existing tests cannot hang before 09:00."""
    hhmm = str(step.get("not_before_hhmm") or "").strip()
    rec = {"result": "off", "hhmm": hhmm or None, "waited_min": 0.0, "sdir_waited_min": 0.0, "sdir_result": "clear"}
    if not hhmm or parse_hhmm(hhmm) is None:
        return rec
    injected = now_fn is not None or sleep_fn is not None
    now_fn = now_fn or datetime.now
    sleep_fn = sleep_fn or time.sleep
    name = step.get("name") or step.get("label") or step["id"]
    st_nb = _hold_plan_step(status, f"{step['id']}_not_before",
                            f"Wait until {hhmm} to start {name} (SDIR may run)")
    st_sw = _hold_plan_step(status, f"{step['id']}_sdir_wait",
                            f"Wait for SDIR / Clark Kent to finish before {name}")

    if (not injected) and PW.under_test():
        log.info(f"{step['id']}: not_before {hhmm} skipped in tests (call wait_auth_cron_not_before with a fake clock to test the wait)")
        status.set(st_nb, "skipped", "skipped in tests")
        status.set(st_sw, "skipped", "skipped in tests")
        rec["result"] = "skipped_in_tests"
        return rec

    t0 = now_fn()
    until = today_at_hhmm(hhmm, t0)
    rec["until"] = until.isoformat(timespec="seconds")
    try:
        if t0 >= until:
            log.info(f"{step['id']}: not_before {hhmm} already reached ({t0:%I:%M %p}) - no clock wait")
            status.set(st_nb, "skipped", f"already {t0:%I:%M %p}, not_before is {hhmm}")
            rec["result"] = "already"
        else:
            update_running_sdir_ok(True)
            update_running_dialer_ok(True)   # 2026-11-23: the 8:35 AM 0 Pay auto-send may refresh + send during this clock hold
            _set_not_before_wait(status, step["id"], t0, until, f"{name} does not start before {hhmm}", "clock")
            status.set(st_nb, "running", f"waiting until {until:%I:%M %p}; SDIR may run")
            status.data["now"] = f"Waiting until {until:%I:%M %p} to start {name} (SDIR may run during this hold)"
            status.save()
            log.info(f"{step['id']}: waiting until {until:%I:%M %p} (not_before {hhmm}) - SDIR may run during this hold. "
                     f"Nothing else in this step starts yet.")
            if on_event:
                on_event()

            def beat(left, _now):
                status.data["now"] = (f"Waiting until {until:%I:%M %p} to start {name} "
                                      f"({left:.0f} min left; SDIR may run)")
                return (f"Planned wait before {name}: {left:.0f} min left (starts at {until:%I:%M %p}; "
                        f"SDIR may run during this hold)")

            def ctl():
                if controls:
                    controls(f"waiting until {hhmm} to start {name}")

            _hold_loop(log, status, ctl, until, beat, HOLD_POLL_SECONDS, now_fn, sleep_fn)
            update_running_dialer_ok(False)  # close the 0 Pay window FIRST; _wait_sdir_after_hold then checks dialer_auto.running
            rec["waited_min"] = round((now_fn() - t0).total_seconds() / 60, 1)
            rec["result"] = "waited"
            status.set(st_nb, "pass", f"waited until {until:%I:%M %p} ({rec['waited_min']:g} min)")
            log.ok(f"{step['id']}: {hhmm} reached after {rec['waited_min']:g} min - checking SDIR / Clark Kent before starting")

        rec.update(_wait_sdir_after_hold(prof, log, status, step, st_sw, controls, on_event,
                                         now_fn, sleep_fn, sdir_probe, SDIR_AFTER_HOLD_POLL))
        return rec
    finally:
        try:
            update_running_dialer_ok(False)
            update_running_sdir_ok(False)
            _clear_not_before_wait(status)
        except Exception:  # noqa: BLE001
            pass

def load_run_status(run_id: str, log_path: Path) -> "ChainStatus":
    """ChainStatus bound to an EXISTING run's state file (never re-created blank). publish stays False: the panel's
    chain_status.json is not touched; only state\\chain_status_<run_id>.json is updated."""
    p = STATE_DIR / f"chain_status_{run_id}.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    st = object.__new__(ChainStatus)
    try:      # the panel's chain_status.json is updated too, but ONLY when it still shows this same run
        same = json.loads(Path(STATUS_PATH).read_text(encoding="utf-8")).get("run_id") == run_id
    except (OSError, ValueError):
        same = False
    st.path, st.publish, st.data = STATUS_PATH, same, data
    st.data.setdefault("steps", [])
    return st


def run_resume(args, cfg: dict) -> int:
    """2026-10-27 (Owner approved idea 3): re-run ONLY an end step (the Mail-In step) of TODAY's chain run, without the
    crons. Allowed only when today's chain finished (daily lock result PASS) and no chain run is in progress. Every guard of the step
    itself still applies: E2 skips loans the mail-in ledger already posted and the Loan Mod bot skips loans with a payment today;
    """
    which = str(args.resume).lower()
    prof = main_profile(cfg)
    ecfg = main_effective_cfg(cfg, prof)
    live = main_is_live(prof, args)
    lock = read_state_json(daily_lock_path("chain"), "Today's chain lock") or {}
    run_id = str(lock.get("run_id") or "")
    log = ChainLog(LOG_DIR / f"chain_{run_id or 'none'}_resume_{which}_{datetime.now():%H%M%S}.log")
    log.info("=" * 78)
    log.info(f"PC2 CRON CHAIN - RESUME {which.upper()} ONLY (no crons)   today's run {run_id or '-'}   "
             f"{'LIVE' if live else 'PRACTICE'}   by {os.environ.get('USERNAME')} on {os.environ.get('COMPUTERNAME')}")
    log.info("=" * 78)
    if not run_id or str(lock.get("result") or "").upper() != "PASS":
        log.fail(f"refused: today's chain has not finished with PASS (daily lock: {lock.get('result') or 'none'}) - "
                 f"an end step only runs after the crons passed")
        return 2
    if not (STATE_DIR / f"chain_status_{run_id}.json").is_file():
        log.fail(f"refused: no status file for today's run {run_id}")
        return 2
    try:
        take_running_lock(log, f"{run_id}_resume_{which}")
    except ChainStop as exc:
        log.fail(f"refused: {exc}")
        return 2
    rc = 1
    try:
        status = load_run_status(run_id, log.path)
        run_dir = EXPORT_DIR / run_id
        status.data.setdefault("resumes", []).append({"step": which, "at": _now(), "live": live,
                                                       "by": os.environ.get("USERNAME"), "log": str(log.path)})
        if which == "e2":
            out = run_e2(ecfg, prof, log, status, run_dir, args, live, run_id, prog=DayProgress("chain"), sms=None)
            try:
                e2_save_fallback(ecfg, log, status, run_dir)
            except Exception as exc:  # noqa: BLE001
                log.warn(f"E2 save step crashed: {type(exc).__name__}: {exc}")
        else:
            raise ChainStop(f"unknown end step: {which}")
        status.save()
        log.info(f"RESUME {which.upper()} done: {out.get('result')} - {out.get('detail', '')}")
        rc = 0 if str(out.get("result") or "").startswith(("PASS", "SKIPPED", "PRACTICE")) else 1
    finally:
        release_running_lock()
    return rc


def run_main(args, cfg: dict) -> int:
    import atexit
    W, S, SMS = _W(), _S(), _SMS()
    t_run_start = time.time()
    prof = main_profile(cfg)
    ecfg = main_effective_cfg(cfg, prof)
    live = main_is_live(prof, args)
    test_flags = bool(getattr(args, "skip_refresh", False) or getattr(args, "only", ""))
    lock_kind = ("chain_test" if test_flags else "chain") if live else ("chain_test" if test_flags else "chain_dry")
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = LOG_DIR / f"chain_{run_id}.log"
    log = ChainLog(log_path)
    flags = {"dry_run": not live, "profile": "main", "unattended": bool(getattr(args, "unattended", False)),
             "skip_refresh": bool(getattr(args, "skip_refresh", False)), "override_lock": bool(getattr(args, "override_lock", False)),
             "only": getattr(args, "only", "") or "", "user": os.environ.get("USERNAME"), "host": os.environ.get("COMPUTERNAME")}
    steps = list(ecfg["chain"])
    if flags["only"]:
        want = {s.strip() for s in flags["only"].split(",") if s.strip()}
        steps = [s for s in steps if s["id"] in want]
    modes = {s["id"]: step_mode(ecfg, s, live) for s in steps}
    log.info("=" * 78)
    log.info(f"PC2 CRON CHAIN - MAIN CHAIN (all three crons)   run {run_id}")
    mode_txt = ("LIVE - " + ", ".join(f"{s.get('name')}={'LIVE' if modes[s['id']][0] else 'practice'}" for s in steps)) if live \
        else "PRACTICE - nothing will be started, only logged"
    log.info(f"Bot starts: {mode_txt}")
    log.info("Steps: " + " -> ".join(("refresh -> " if s.get("refresh_before", True) else "") + ("ITA (skipped when the refresh did it) -> " if s.get("ita_update_before_export") else "")
                                     + f"{s.get('name')} ('{s.get('sheet')}')" for s in steps) + ".  No dialer, no PrivateCompany7.")
    log.info(f"By {flags['user']} on {flags['host']}   log: {log_path}")
    log.info("=" * 78)
    sms = MainSms(ecfg, prof, log, live)
    status = ChainStatus(run_id, lock_kind, not live, log_path, flags)
    status.data["profile"] = "main"
    status.data["profile_label"] = prof.get("label", "PC2 Cron Chain")
    status.data["step_modes"] = {k: ("LIVE" if v[0] else "PRACTICE") for k, v in modes.items()}
    run_dir = EXPORT_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = None
    result, err, kind = "FAIL", "", "FAILED"
    t_start = time.time()
    ctx = {"status": status, "prof": prof, "live": live, "unattended": flags["unattended"], "run_dir": run_dir,
           "owner": False, "lock_taken": False, "final": False, "lock_path": None}

    def write_exit(outcome, e, note, extra=None):
        try:
            text = build_main_what_happened(status.data, prof, outcome=outcome, err=e, live=live, unattended=flags["unattended"],
                                            written_by="chain.py", email_note=note, run_dir=run_dir, extra=extra)
            S.write_what_happened(text, live, run_dir, owner=ctx["owner"])
            return text
        except Exception:  # noqa: BLE001
            return None

    def guard():
        if ctx["final"]:
            return
        why = "the program exited before it could write its own final summary"
        for fn in (lambda: status.finish("FAIL", why), lambda: update_daily_lock(ctx.get("lock_path"), run_id, "FAIL"), release_running_lock,
                   lambda: ctx.get("heartbeat") and ctx["heartbeat"].stop("FAIL")):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        write_exit("ENDED UNEXPECTEDLY", why, "unknown - the fallback path does not send email")
        ctx["final"] = True

    atexit.register(guard)
    try:
        try:
            if live and lock_kind == "chain":
                # 2026-12-02 (Owner, item 3): one owner per day across both PCs - claimed FIRST (before the Clark Kent / Notes
                # wait and the daily lock), so the 5:20 standby never mistakes a waiting run for one that never started.
                ctx["owner_dir"], ctx["owner_day"] = shared_dir_for(cfg), datetime.now()
                take = bool(getattr(args, "override_lock", False)) and is_owner()   # Owner's own rerun may take the day over
                try:
                    orec = CO.claim(ctx["owner_dir"], ctx["owner_day"], run_id, take_over=take)
                except CO.OwnerUnknown as exc:
                    raise ChainStop(f"could not check who owns today's chain: {exc}") from exc
                if orec.get("taken_over_from"):
                    log.warn(f"OWNER TAKEN OVER by {OWNER_USER} on {OWNER_HOST} (--override-lock): today's chain belonged to "
                             f"{CO.describe(orec['taken_over_from'])}")
                log.info(f"Today's chain is owned by this PC ({orec['pc']}) - {CO.owner_path(ctx['owner_dir'], ctx['owner_day']).name}"
                         + (" (resumed)" if orec.get("resumed_at") else ""))
                ctx["heartbeat"] = CO.Heartbeat(ctx["owner_dir"], ctx["owner_day"], run_id).start()
            if flags["unattended"]:      # 2026-10-22: a scheduled run starts only after Clark Kent / Notes have finished (not S.D.I.R: S.D.I.R waits for the chain)
                status.data["sdir_gate"] = wait_for_sdir(log, prof)
            prior, prior_alive = S.peek_running_file()
            take_running_lock(log, run_id)
            ctx["lock_taken"] = True
            if prior and not prior_alive:
                log.warn(f"cleanup: the previous run {prior.get('run_id', '?')} (pid {prior.get('pid', '?')}) ended without finishing. Its stale "
                         f"chain.running was replaced. Nothing it had finished is lost - finished steps are skipped.")
            try:
                fp = PW.foreign_now([os.getpid()], (cfg.get("command_center") or {}).get("hub_dist", ""))
                if fp:
                    log.warn(f"{len(fp)} other Command Center bot / chromedriver process(es) are running on this PC ({PW.describe(fp)}).")
            except Exception:  # noqa: BLE001
                pass
            S.remove_stale_control_flags(log, t_run_start)
            sg = prof.get("safeguards") or {}
            if getattr(args, "reset_test_lock", False) and live:
                log.warn("--reset-test-lock ignored: it is for practice only - live locks are never reset automatically")
            elif not live and lock_kind.endswith("_dry") and (getattr(args, "reset_test_lock", False) or sg.get("auto_reset_test_locks")):
                S.reset_test_locks(log, lock_kind)
            override = bool(getattr(args, "override_lock", False)) or consume_override_once(log)
            lock_path = check_daily_lock(log, lock_kind, override, run_id)
            ctx["lock_path"], ctx["owner"] = lock_path, True
            status.publish = True
            status.save()
            n = len(steps)
            status.set_plan(main_plan(ecfg, steps) + ([] if flags["only"] or flags["skip_refresh"] else e2_plan(ecfg)))
            write_exit("IN PROGRESS", "", "none yet")
            main_preflight(ecfg, prof, args, live, log, status)
            prog = DayProgress(lock_kind)
            sms.send("started", msg_main_started(f"{datetime.now():%a %m/%d %I:%M%p}".replace(" 0", " "), steps, modes))
            for i, step in enumerate(steps, start=1):
                if prog.done(step["id"], "bot_done"):
                    log.ok(f"STEP {i}/{n} SKIPPED - already finished earlier today: {step['label']} "
                           f"(run {prog.data[step['id']]['bot_done']['run_id']}). A finished cron is never run twice.")
                    status.set(status.add(f"{step['id']}_wait", f"{step['label']} - already finished today"), "skipped",
                               "already finished earlier today (resume)")
                    continue
                try:
                    run_main_step(ecfg, prof, log, status, step, i, n, prog, run_dir, args, live, run_id,
                                  on_event=lambda: (write_exit("IN PROGRESS", "", "none yet"), sms.retry_events(status)), sms=sms)
                except ChainSkip as sk:
                    log.warn(f"STEP {i}/{n} SKIPPED from the panel ({sk}): {step['label']}")
                    have = {s["id"] for s in status.data["steps"]}
                    for p in status.data.get("plan") or []:
                        if p["id"].startswith(step["id"] + "_") and p["id"] not in have:
                            status.set(status.add(p["id"], p["label"]), "skipped", "skipped from the panel")
            try:
                W.guarded_controls(log, status, "before E2 (PrivateCompany2 Mail-In)", args, prof)
                run_e2(ecfg, prof, log, status, run_dir, args, live, run_id, prog=prog, sms=sms)
            except ChainSkip as sk:
                log.warn(f"E2 SKIPPED from the panel ({sk}) - the crons keep their result")
                status.data["e2"] = {"enabled": True, "mode": e2_mode(ecfg).upper(), "result": "SKIPPED", "detail": "skipped from the panel", "live": False}
            try:      # 2026-10-26 E2 wrote into Test PC2: one Save now (never Quits Excel)
                e2_save_fallback(ecfg, log, status, run_dir)
            except Exception as exc:  # noqa: BLE001 - never changes the crons' result
                log.warn(f"E2 save step crashed: {type(exc).__name__}: {exc}")
            try:      # 2026-12-02 the file lives on another PC (Ops Lead's run): close ONLY Test PC2 if saved
                close_workbook_at_end(ecfg, log, status)
            except Exception as exc:  # noqa: BLE001 - never changes the crons' result
                log.warn(f"closing Test PC2 at the end crashed (left open): {type(exc).__name__}: {exc}")
            write_exit("IN PROGRESS", "", "none yet")
            result, kind = ("PASS" if live else "PASS (DRY RUN)"), "PASSED"
            if status.data.get("incomplete") and live:
                result, kind, err = "INCOMPLETE", "INCOMPLETE", incomplete_summary(status.data)
                log.fail(f"CHAIN INCOMPLETE: {err}")
        except CO.NotOwner as exc:      # 2026-12-02: the other PC owns today's chain - a correct no-op, no failure email / text
            err, result, kind = str(exc), "NOT_OWNER", "NOT_OWNER"
            log.warn(f"NOT RUNNING HERE: {err}")
        except ChainIncomplete as exc:
            err, result, kind = str(exc), "INCOMPLETE", "INCOMPLETE"
            log.fail(f"CHAIN INCOMPLETE: {err}")
        except ChainStop as exc:
            err = str(exc)
            if status.data.get("stopped_by_user"):
                result, kind = "STOPPED", "STOPPED"
            log.fail(f"CHAIN STOPPED: {err}")
        except (KeyboardInterrupt, SystemExit) as exc:
            err = "interrupted - " + (str(exc) or "Ctrl+C, the window was closed, or the process was asked to end")
            kind = "INTERRUPTED"
            log.fail(f"CHAIN INTERRUPTED: {err}")
        except Exception as exc:  # noqa: BLE001
            import traceback
            err, kind = f"{type(exc).__name__}: {exc}", "CRASHED"
            log.fail(f"CHAIN CRASHED: {err}")
            for ln in traceback.format_exc().splitlines():
                log.fail("   " + ln)
        finally:
            for fn in (lambda: status.finish(result, err), lambda: update_daily_lock(lock_path, run_id, result), release_running_lock,
                       lambda: ctx.get("heartbeat") and ctx["heartbeat"].stop(result)):
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    log.warn(f"cleanup step failed: {type(exc).__name__}: {exc}")
            if ctx["lock_taken"]:
                for f in (SKIP_FLAG, STOP_FLAG):
                    try:
                        f.unlink()
                    except OSError:
                        pass
            outcome = ("PASSED" if live else "PASSED (PRACTICE)") if kind == "PASSED" else kind
            write_exit(outcome, err, "being sent now - see the log" if live and kind not in ("STOPPED", "PASSED") else "see below")
        # ---- 2026-10-28 results history (Owner: collections / amounts vs declines per day for the panel's Results tab).
        # Its own try: any failure only logs a warning - it never changes the run's result, the report or the email.
        try:
            import results_history as RH
            n_rh = RH.append_run(status.data, STATE_DIR)
            if n_rh:
                log.info(f"results history: {n_rh} row(s) -> state\\results_history.csv")
        except Exception as exc:  # noqa: BLE001
            try:
                log.warn(f"results history not written (the run's result is unchanged): {type(exc).__name__}: {exc}")
            except Exception:  # noqa: BLE001
                pass
        notified = None
        try:
            report = build_main_report(status.data, prof, live)
            (run_dir / "CHAIN_REPORT.txt").write_text(report + "\n", encoding="utf-8")
            (STATE_DIR / f"chain_report_{run_id}.json").write_text(
                json.dumps({"result": result, "error": err, "report": report, "status": status.data}, indent=2, default=str), encoding="utf-8")
            log.info("")
            for ln in report.splitlines():
                log.info(ln)
            day = f"{datetime.now():%a %m/%d}"
            if result.startswith("PASS"):
                if (prof.get("notify") or {}).get("send_summary", True):
                    nres = int((status.data.get("auto_resume") or {}).get("used") or 0)
                    subj0 = (f"PC2 Cron Chain finished OK - {day}" + (f" (after {nres} automatic resume{'s' if nres != 1 else ''})" if nres else "")
                             + ("" if live else " (PRACTICE)"))
                    subj, body = subj0, report + "\n"
                    if live:
                        import results_history as RH
                        subj, body = _snapshot(subj0, report + "\n", lambda SE: SE.chain_ok(status.data, RH.rows_for_run(status.data)))
                    notified = W.notify(ecfg, prof, log, live, subj, body)
            elif result not in ("STOPPED", "NOT_OWNER"):     # NOT_OWNER: the other PC runs today's chain (no alert)
                what = build_main_what_happened(status.data, prof, outcome=outcome, err=err, live=live, unattended=flags["unattended"],
                                                written_by="chain.py (emailed copy)", email_note="this email", run_dir=run_dir)
                files = (run_dir / "CHAIN_REPORT.txt", run_dir / "WHAT_HAPPENED.txt")
                if kind == "INCOMPLETE":
                    subj, body = _snapshot(f"PC2 CRON CHAIN INCOMPLETE - {day} - {W.incomplete_short(status.data) or err[:90]}",
                                           main_incomplete_body(status.data, report) + "\n\n----- WHAT HAPPENED -----\n" + what,
                                           lambda SE: SE.chain_stopped(status.data, steps, "INCOMPLETE", err or result,
                                                                       W.incomplete_short(status.data) or W.failed_step_label(status.data)), files)
                else:
                    subj, body = _snapshot(f"PC2 CRON CHAIN FAILED - {day} - {W.failed_step_label(status.data)}",
                                           main_failure_body(status.data, report) + "\n\n----- WHAT HAPPENED -----\n" + what,
                                           lambda SE: SE.chain_stopped(status.data, steps, "FAILED", err or result,
                                                                       W.failed_step_label(status.data)), files)
                notified = W.notify(ecfg, prof, log, live, subj, body, problem=True)
        except Exception as exc:  # noqa: BLE001
            log.warn(f"final report/email step failed: {type(exc).__name__}: {exc}")
        try:
            if result.startswith("PASS"):
                rows = [(s.get("name") or s["id"], (W._step(status, f"{s['id']}_export") or {}).get("rows")) for s in steps]
                sms.send("finished", SMS.msg_finished(_hms(time.time() - t_start), rows, int((status.data.get("auto_resume") or {}).get("used") or 0)))
            elif kind == "INCOMPLETE":
                inc = status.data.get("incomplete") or []
                why = "; ".join(f"{int(i.get('never') or 0):,} of {int(i.get('total') or 0):,} rows never attempted ({i.get('bot_name') or i.get('bot_id')})"
                                for i in inc) or err
                if any(i.get("stop") for i in inc):
                    why += ". Chain stopped; nothing after it ran."
                sms.send("stopped", SMS.msg_stopped(kind, W.failed_step_label(status.data), why))
            elif result != "NOT_OWNER":
                sms.send("stopped", SMS.msg_stopped(kind, W.failed_step_label(status.data), err or result))
        except Exception:  # noqa: BLE001
            log.warn(SMS.FAIL_LINE)
        write_exit(outcome, err, W._email_note(live, kind, result, prof, notified).replace("profiles.weekend", "main_chain"))
        ctx["final"] = True
        return _report(log, status, result, err, t_start)
    finally:
        try:
            atexit.unregister(guard)
        except Exception:  # noqa: BLE001
            pass
        if not ctx["final"]:
            guard()


def run_standby(args, cfg: dict, now_fn=None, sleep_fn=None, peers_fn=None, runner=None, notifier=None) -> int:
    """2026-12-02 (Owner, item 3): task 'PC2 Cron Chain Standby' on Owner's PC, weekdays 5:20 AM (installed OFF until Owner
    has seen a dry run). Runs today's chain on THIS PC only when no PC has claimed it (the 12/01 case: Ops Lead's PC sat at the
    sign-in screen). Never takes over a run that already started - an owner that went quiet is an alert, not a takeover.
    --dry-run: decide and print only (no claim, no run, no email). Returns the chain's exit code when it runs."""
    now_fn = now_fn or datetime.now
    sleep_fn = sleep_fn or time.sleep
    peers_fn = peers_fn or CO.peers_today
    runner = runner or run_main
    log = ChainLog(LOG_DIR / f"standby_{now_fn():%Y%m%d_%H%M%S}.log")
    dry = bool(getattr(args, "dry_run", False))
    log.info(f"PC2 CRON CHAIN STANDBY on {os.environ.get('COMPUTERNAME')} at {now_fn():%a %m/%d %H:%M}" + ("   (DRY RUN - decision only)" if dry else ""))
    days = [str(d)[:3].title() for d in (main_profile(cfg).get("days") or [])]   # the chain's own days (main_chain.days)
    if days and f"{now_fn():%a}" not in days:
        log.info(f"Today is not a chain day ({', '.join(days)}) - nothing to do.")
        return 0
    cdir = shared_dir_for(cfg)
    while True:
        now = now_fn()
        try:
            owner = CO.read_owner(cdir, now)
        except CO.OwnerUnknown as exc:
            log.warn(f"STANDBY: cannot read the shared owner file ({exc}) - not starting anything")
            return 1
        decision, why = CO.decide_standby(owner, peers_fn(now), now)
        log.info(f"STANDBY decision: {decision.upper()} - {why}")
        if decision == "wait":
            if dry:
                log.info("(dry run: a real standby would check again in 2 min)")
                return 0
            sleep_fn(CO.STANDBY_WAIT_S)
            continue
        break
    if dry:
        log.info("(dry run: nothing claimed, nothing started, nothing emailed)")
        return 0
    prof = main_profile(cfg)
    notify = notifier or (lambda subj, body: _W().notify(main_effective_cfg(cfg, prof), prof, log, True, subj, body, problem=True))
    if decision == "alert":
        try:
            notify(f"PC2 CRON CHAIN STANDBY - check today's chain - {now:%a %m/%d}", f"The 5:20 standby on this PC did NOT start the chain.\n\n{why}\n")
        except Exception as exc:  # noqa: BLE001
            log.warn(f"standby alert email failed: {type(exc).__name__}: {exc}")
        return 1
    if decision != "run":
        return 0
    try:
        notify(f"PC2 CRON CHAIN STANDBY - running today's chain on {os.environ.get('COMPUTERNAME')} - {now:%a %m/%d}",
               f"{why}.\n\nThe normal unattended chain starts now on this PC; it claims the day first, so the other PC's chain "
               "will not run today even if that PC comes back.\n")
    except Exception as exc:  # noqa: BLE001
        log.warn(f"standby email failed (the chain still starts): {type(exc).__name__}: {exc}")
    args.unattended = True
    log.info("STANDBY: starting the normal unattended chain on this PC")
    return runner(args, cfg)


def show_main_plan(cfg: dict) -> int:
    prof = main_profile(cfg)
    ecfg = main_effective_cfg(cfg, prof)
    live = bool(prof.get("real_start"))
    print("PC2 CRON CHAIN - MAIN CHAIN (read-only plan, nothing started)")
    print(f"  real_start (top) = {live}   bots: " + ", ".join(f"{k}={v['real_start']}" for k, v in prof["bots"].items()))
    for n, step in enumerate(ecfg["chain"], 1):
        real, why = step_mode(ecfg, step, True)
        b = ecfg["bots"][step["bot"]]
        print(f"  {n}. {'refresh -> ' if step.get('refresh_before', True) else ''}{'ITA (skipped when the refresh did it) -> ' if step.get('ita_update_before_export') else ''}"
              f"export '{step['sheet']}' -> {step.get('name')} [{b['name']} bot, timeout {b.get('finish_timeout_minutes')} min]  "
              f"step switch={step.get('real_start')}  -> {'LIVE when real_start is on' if real else 'PRACTICE (' + why + ')'}")
    for i, (sid, lab) in enumerate(main_plan(ecfg, ecfg["chain"]) + e2_plan(ecfg), 1):
        print(f"     {i:>2}. {lab}")
    real2, why2 = e2_is_live(ecfg, live)
    print(f"  E2 PrivateCompany2 Mail-In: mode {e2_mode(ecfg)} -> {'LIVE' if real2 else 'no posting (' + why2 + ')'}")
    return 0


# ----------------------------------------------------------------------------- startup crash alert (2026-10-23 review fix #10)
def _email_cfg_fallback() -> dict:
    """config.json, or - when it cannot be read (a typo is the likely startup crash) - the newest config.json.bak_* that parses.
    Only used to find the email settings (Command Center folder + SMTP file), which rarely change."""
    try:
        return load_config()
    except Exception:  # noqa: BLE001
        pass
    for p in sorted(ROOT.glob("config.json.bak*"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
    return {}


def startup_crash_alert(exc: BaseException, argv: list[str]) -> int:
    """A scheduled run crashed before its own reporting could start (config typo, import error, ...). Before: a traceback into a
    hidden console and no alert at all. Now: the traceback is saved under logs\\ and Owner is emailed. Never raises."""
    import traceback
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    path = LOG_DIR / f"startup_crash_{stamp}.txt"
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(f"PC2 Cron Chain crashed while starting ({' '.join(argv)}) at {datetime.now():%m/%d/%Y %I:%M %p}\n\n{tb}",
                        encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if PW.under_test():
        return 1
    try:
        cfg = _email_cfg_fallback()
        prof = {"notify": dict((cfg.get("main_chain") or {}).get("notify") or {})}
        log = ChainLog(LOG_DIR / f"startup_crash_{stamp}.log")
        body = (f"The scheduled PC2 Cron Chain crashed while STARTING, before it could check or run anything. Nothing was refreshed, "
                f"exported or started.\n\nError: {type(exc).__name__}: {exc}\nTime: {datetime.now():%m/%d/%Y %I:%M %p} CT   Machine: "
                f"{os.environ.get('COMPUTERNAME', '')}\nFull traceback: {path}\n\nMost likely: a typo in config.json (check the newest edit) "
                f"or a missing file. Fix it, then run run_chain.bat (or the panel's Start Chain) if today's run is still wanted.\n\n{tb[-3000:]}")
        _W().notify(cfg, prof, log, True, f"PC2 CRON CHAIN DID NOT START - startup crash - {datetime.now():%a %m/%d}", body, problem=True)
    except Exception:  # noqa: BLE001
        pass
    return 1


def scheduled_entry(argv: list[str] | None = None) -> int:
    """Command-line entry. A scheduled (--unattended) run that crashes before run_main's own reporting is caught and alerted;
    interactive runs behave exactly as before (the traceback shows in the window)."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if "--unattended" not in argv:
        return main(argv)
    try:
        return main(argv)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        return startup_crash_alert(exc, argv)


if __name__ == "__main__":
    sys.modules.setdefault("chain", sys.modules[__name__])   # weekend.py / weekend_safeguards.py import "chain": same module, same ChainStop
    raise SystemExit(scheduled_entry())
