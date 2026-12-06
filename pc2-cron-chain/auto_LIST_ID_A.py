#!/usr/bin/env python3
"""Dialer Monday-Saturday auto-send (HUB-PC): 0 Pay Dialer (PrivateCompany7 list LIST_ID_B) by default.

2026-11-19 6:08 PM CT Owner: "the LIST_ID_B 0 pay dialer is the one that gets
automated to send out by 9am instead of the LIST_ID_A dialer". The 8:35 AM task now sends
the 0 Pay list (--dialer-id zero_pay, the default). LIST_ID_A no longer auto-sends; it is
still here as --dialer-id delinquent_LIST_ID_A (manual / tests) and has its panel button.
Everything below that says "LIST_ID_A" is the original 11/12 design and applies to whichever
dialer id the run was started with (labels, receipts, state file and failure note are
per dialer). The 0 Pay run also refuses to send if any 'PrivateCompany4' finance company row is
in the export (see privatecompany4_guard). PrivateCompany7 upload stays OFF for both.

ORIGINAL DESIGN (LIST_ID_A):

Owner approved this on 11/12/2026 at 3:14 PM CT and asked Grok to build it
(not Claude). A Task Scheduler job "LIST_ID_A Delinquent Dialer Auto" starts at
8:35 AM CT Monday-Saturday, does a fresh Test PC2 refresh, and emails the LIST_ID_A
list by about 9:00. The task is created DISABLED until Owner OKs a live
no-email test and then turns it on.

This is a WRAPPER. It does not change chain.py. It cannot simply call

    python chain.py --dialer-id delinquent_LIST_ID_A --refresh

because that path waits up to 30 minutes for a panel confirmation and then
cancels. The wrapper imports the same helpers the button uses (refresh,
export, formula check, Bot_Report SMTP) and skips the confirmation, which
is the point of an approved auto-send.

Pre-checks, re-tried every 4 minutes until 9:15 AM CT:
  (a) today's 5:05 AM chain has finished (daily lock is PASS or INCOMPLETE,
      and no live chain process / running lock);
  (b) Test PC2 is not in a conflicting state (see test_pc2_conflict);
  (c) no PC2 Sheet Refresh or other Test PC2 work is running.

2026-11-23 (Owner "Fix it so that the 0 pay sends"): the chain now holds Auth Cron
until 9:00 AM, so chain.running stays up past 9:15 and (a) never passed. (a) now also passes
when today's chain is IDLE in that clock hold and has opened the window for this job
(chain.running.dialer_auto_ok, live chain pid, today's run id). PrivateCompany2 and Auth Inhouse are
done by then and nothing in the chain touches Test PC2 until Auth Cron's refresh. This job
then takes state\\dialer_auto.running (NOT chain.running, which the chain keeps), re-reads
the flag, and refreshes/exports; the chain clears the flag at 9:00 and waits for
dialer_auto.running to go away before Auth Cron starts. (b) and (c) are unchanged. If the
window closed before the lock was taken, the job goes back to waiting the old way.

If today's LIST_ID_A list was already emailed (manual button or an earlier auto
run), the job SKIPS: it does not refresh, and it does not send a "did not
send" note.

On any failure (still blocked at 9:15, refresh/export error, failed formula
check) the list is NOT sent. A plain note goes ONLY to
owner@example.com and manager@example.com, via the same
Bot_Report SMTP the button uses.

Flags:
  --check-only   run the pre-checks once, print them, start nothing, send nothing
  --no-email     full refresh + export + formula check, send nothing
                 (ready for Owner's live test; do not use until he says so)

Phone dedupe stays off (raw list). The BB="Keep" filter (2026-11-20, was BE) is required after
the refresh and is intentional. This job never starts a collection bot,
never takes the daily chain lock, never touches Chrome, and never kills a
process. It does not open or save Test PC2 itself -- only the existing
refresh code path does that.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, time as dt_time, timedelta
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import shared_sends as SS  # noqa: E402  2026-12-02: one 'sent today' record for both PCs (C:\PC2 Workbook\_control)

# 2026-12-02: the clean-save copy + build (Dialer Call Audit\_internals\send_LIST_ID_A_snapshot.py, stdlib-only at import).
# Used only while today's chain runs on ANOTHER PC and sits in its 9:00 hold (see chain_site). If it can't be loaded, that
# path stops with a plain 'did not send' reason; every other path is unchanged.
SNAPSHOT_DIR = ROOT.parent / "Dialer Call Audit" / "_internals"
try:
    if str(SNAPSHOT_DIR) not in sys.path:
        sys.path.append(str(SNAPSHOT_DIR))
    import send_LIST_ID_A_snapshot as SNAP
except Exception:  # noqa: BLE001
    SNAP = None

LOG_DIR = ROOT / "logs"
STATE_DIR = ROOT / "state"
EXPORT_DIR = ROOT / "exports"

DIALER_ID = "delinquent_LIST_ID_A"      # legacy default of the helper functions (LIST_ID_A); run() uses DEFAULT_AUTO_DIALER
DEFAULT_AUTO_DIALER = "zero_pay"   # what the 8:35 AM task sends (2026-11-19)
FAILURE_SUBJECT = "LIST_ID_A Delinquent Dialer did not send today"
# Per-dialer wording / files. 'short' is what the pre-check text calls the list.
PROFILES = {
    "delinquent_LIST_ID_A": {"short": "LIST_ID_A", "title": "LIST_ID_A DELINQUENT DIALER AUTO",
                        "report_title": "LIST_ID_A Delinquent Dialer Auto", "list_name": "LIST_ID_A Delinquent Dialer",
                        "button": "LIST_ID_A", "state_prefix": "auto_LIST_ID_A_", "log_prefix": "auto_LIST_ID_A_",
                        "failure_subject": "LIST_ID_A Delinquent Dialer did not send today",
                        "no_privatecompany4": False},
    "zero_pay": {"short": "0 Pay", "title": "0 PAY DIALER AUTO (PrivateCompany7 list LIST_ID_B)",
                 "report_title": "0 Pay Dialer Auto", "list_name": "0 Pay Dialer",
                 "button": "0 Pay Dialer", "state_prefix": "auto_zero_pay_", "log_prefix": "auto_zero_pay_",
                 "failure_subject": "0 Pay Dialer did not send today",
                 "no_privatecompany4": False},   # 2026-11-25 Owner: PrivateCompany4 now ON the 0 Pay list
}


def profile(dialer_id: str | None = None) -> dict:
    return PROFILES[dialer_id or DIALER_ID]
FAILURE_TO = ("owner@example.com", "manager@example.com")
COMPANY_DOMAIN = "@example.com"
DEADLINE = dt_time(9, 15)          # give up waiting at 9:15 AM CT
# 2026-12-02 (Owner, item 2): 0 Pay does not give up at 9:15 - from then on it keeps trying every RETRY_SECONDS to build the
# list from a COPY of the last clean Test PC2 save (send_LIST_ID_A_snapshot rule) while the chain still holds the workbook, and
# takes the normal refresh path if the workbook frees up. It stops at LATE_UNTIL (the 0 Pay call audit's 11:00 start).
LATE_CLEAN_COPY_DIALERS = ("zero_pay",)
LATE_UNTIL = dt_time(11, 0)
RETRY_SECONDS = 240                # 4 minutes (inside the 3-to-5 range)
WORKBOOK_NAME = "Test PC2 COl Cron and Dialer for BOT.xlsx"
AUTO_STATE_PREFIX = "auto_LIST_ID_A_"   # LIST_ID_A: state/auto_LIST_ID_A_YYYY-MM-DD.json (0 Pay: auto_zero_pay_YYYY-MM-DD.json, see PROFILES)

# Tests replace these. Real SMTP is also refused when unittest/pytest is loaded.
_sleep = time.sleep
_now = datetime.now
_smtp_plain = None     # (to, subject, body) -> receipt dict
_smtp_attach = None    # (to, cc, subject, body, attach) -> receipt dict


# --------------------------------------------------------------------------- logs / clock
class Log:
    """Dated log: every line goes to the file and to stdout."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a", encoding="utf-8")

    def __call__(self, msg: str = "") -> None:
        line = f"{_now():%Y-%m-%d %H:%M:%S}  {msg}"
        print(line, flush=True)
        self._fh.write(line + "\n")
        self._fh.flush()

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:  # noqa: BLE001
            pass


def under_test() -> bool:
    return "unittest" in sys.modules or "pytest" in sys.modules


def today(now: datetime | None = None) -> datetime:
    return (now or _now()).replace(hour=0, minute=0, second=0, microsecond=0)


# --------------------------------------------------------------------------- results
@dataclass
class Check:
    name: str
    ok: bool
    reason: str
    details: dict = field(default_factory=dict)
    skip: bool = False           # already-sent: not a failure


@dataclass
class PrecheckResult:
    ok: bool = False
    skip: bool = False
    reason: str = ""
    checks: list[Check] = field(default_factory=list)
    timed_out: bool = False
    hold: bool = False           # 2026-11-23: ready because the chain is idle in its 9:00 AM Auth Cron hold
    peer: dict | None = None     # 2026-12-02: today's chain runs on this OTHER PC (PC2 Link mirror) - see chain_site

    def add(self, check: Check) -> None:
        self.checks.append(check)


# --------------------------------------------------------------------------- already sent
def auto_state_path(day: datetime, state_dir: Path | None = None, dialer_id: str = DIALER_ID) -> Path:
    return (state_dir or STATE_DIR) / f"{profile(dialer_id)['state_prefix']}{day:%Y-%m-%d}.json"


def load_auto_state(day: datetime, state_dir: Path | None = None, dialer_id: str = DIALER_ID) -> dict | None:
    p = auto_state_path(day, state_dir, dialer_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"unreadable": True}
    except Exception:  # noqa: BLE001
        return {"unreadable": True, "path": str(p)}


def write_auto_state(day: datetime, obj: dict, state_dir: Path | None = None,
                     dialer_id: str = DIALER_ID) -> Path:
    obj = dict(obj)
    obj.setdefault("dialer_id", dialer_id)
    p = auto_state_path(day, state_dir, dialer_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, p)
    return p


def _receipt_counts_as_sent(data: dict) -> bool:
    """True when a dialer_email receipt shows the server accepted at least one person."""
    if data.get("test_only"):
        # 2026-11-19: a test_only_to send (only Owner got it) must not stop the real morning send.
        return False
    accepted = data.get("accepted") or []
    if accepted:
        return True
    # older / partial receipts: a message_id plus a 'to' list also means it went out
    if data.get("message_id") and (data.get("to") or data.get("accepted")):
        return True
    return False


def already_sent_receipts(day: datetime, state_dir: Path | None = None,
                          dialer_id: str = DIALER_ID, shared: bool = True) -> list[dict]:
    """Receipts for a LIST_ID_A list that was already emailed today (button or auto), from this PC's state folder and
    (2026-12-02) the shared record both PCs write (shared=False = this PC's own receipts only).

    An existing file that cannot be read is returned as {unreadable: True} so
    the job SKIPS rather than risk sending a second list. An unreachable shared record counts the same way.
    """
    folder = state_dir or STATE_DIR
    prefix = f"dialer_email_{dialer_id}_{day:%Y%m%d}_"
    found = []
    try:
        paths = sorted(folder.glob(f"dialer_email_{dialer_id}_{day:%Y%m%d}_*.json"))
    except OSError:
        return [{"unreadable": True, "path": str(folder), "error": "could not list state folder"}]
    for p in paths:
        if not p.name.startswith(prefix):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                found.append({"unreadable": True, "path": str(p)})
                continue
            data = dict(data)
            data["_path"] = str(p)
            found.append(data)
        except Exception as exc:  # noqa: BLE001
            found.append({"unreadable": True, "path": str(p), "error": f"{type(exc).__name__}: {exc}"})
    if shared:   # 2026-12-02: the other PC's sends too (shared record next to the shared Test PC2)
        try:
            for r in SS.shared_receipts(shared_dir(folder), dialer_id, day):
                if r.get("unreadable"):
                    r = dict(r, path=r.get("_path"))
                found.append(r)
        except SS.SendBlocked as exc:
            found.append({"unreadable": True, "path": "the shared sent-today record", "error": str(exc)})
    return found


def _disk_cfg() -> dict:
    try:
        return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def shared_dir(state_dir: Path | None = None, cfg: dict | None = None) -> Path | None:
    """The shared sent-today folder for a sender using `state_dir` (the real one only for a real run; see shared_sends)."""
    return SS.resolve(cfg if cfg is not None else _disk_cfg(), Path(state_dir or STATE_DIR), STATE_DIR)


def already_sent_today(day: datetime, state_dir: Path | None = None,
                       dialer_id: str = DIALER_ID) -> Check:
    receipts = already_sent_receipts(day, state_dir, dialer_id)
    sent = [r for r in receipts if not r.get("unreadable") and _receipt_counts_as_sent(r)]
    unread = [r for r in receipts if r.get("unreadable")]
    if sent:
        r = sent[-1]
        when = _fmt_when(r.get("sent_at"))
        rows = r.get("rows")
        rows_txt = f"{int(rows):,} rows, " if rows is not None else ""
        return Check(
            "already_sent",
            ok=True,
            skip=True,
            reason=(f"Today's {profile(dialer_id)['short']} list was already emailed at {when} "
                    f"({rows_txt}{Path(str(r.get('_path', ''))).name}). "
                    f"The auto job will not send it again."),
            details={"receipts": [x.get("_path") for x in sent], "sent_at": r.get("sent_at"),
                     "rows": rows, "to": r.get("to"), "cc": r.get("cc")},
        )
    if unread:
        return Check(
            "already_sent",
            ok=True,
            skip=True,
            reason=(f"A {profile(dialer_id)['short']} email receipt for today exists but cannot be read "
                    f"({unread[0].get('path')}). The auto job will not send, "
                    "to avoid emailing the list twice."),
            details={"unreadable": unread},
        )
    return Check("already_sent", ok=True, skip=False,
                 reason=f"No {profile(dialer_id)['short']} list email receipt for today -- not yet sent.",
                 details={"receipts": []})


def _fmt_when(iso) -> str:
    if not iso:
        return "earlier today"
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", ""))
        return f"{dt:%I:%M %p} CT".lstrip("0")
    except (TypeError, ValueError):
        return str(iso)


# --------------------------------------------------------------------------- (a) chain finished / not running
def daily_lock_path(day: datetime, state_dir: Path | None = None) -> Path:
    return (state_dir or STATE_DIR) / f"daily_lock_{day:%Y-%m-%d}_chain.json"


def running_lock_path(state_dir: Path | None = None) -> Path:
    return (state_dir or STATE_DIR) / "chain.running"


def pid_is_alive(pid: int, tasklist_fn=None) -> bool:
    """True if that PID is in the process list. Fail closed (True) if we cannot check."""
    if not pid:
        return False
    if pid == os.getpid():
        return False
    look = tasklist_fn or _tasklist_has_pid
    try:
        return bool(look(pid))
    except Exception:  # noqa: BLE001
        return True


def _tasklist_has_pid(pid: int) -> bool:
    import procsafe as PS
    out = PS.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], timeout=15).stdout
    return str(pid) in (out or "")


def read_json_if_exists(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"_not_object": True}
    except Exception as exc:  # noqa: BLE001
        return {"_unreadable": True, "error": f"{type(exc).__name__}: {exc}"}


def chain_running_check(state_dir: Path | None = None, tasklist_fn=None) -> Check:
    """(a) no live chain.running lock and no live chain process."""
    p = running_lock_path(state_dir)
    if not p.exists():
        return Check("chain_not_running", True, "No chain.running lock -- no chain process is up.")
    info = read_json_if_exists(p) or {}
    if info.get("_unreadable"):
        return Check("chain_not_running", False,
                     f"The chain.running lock exists but cannot be read ({info.get('error')}). "
                     "Treating the chain as possibly still running.",
                     details=info)
    try:
        proc = int(info.get("pid") or 0)
    except (TypeError, ValueError):
        proc = 0
    if proc and pid_is_alive(proc, tasklist_fn):
        return Check("chain_not_running", False,
                     f"The 5:05 AM PC2 Cron Chain is still running (pid {proc}, "
                     f"run {info.get('run_id') or '?'}).",
                     details={"pid": proc, "run_id": info.get("run_id")})
    return Check("chain_not_running", True,
                 f"A leftover chain.running file is present (pid {proc or '?'} is not alive) "
                 "-- not treating the chain as running.",
                 details={"pid": proc, "stale": True, "run_id": info.get("run_id")})


def chain_finished_check(day: datetime, state_dir: Path | None = None,
                         tasklist_fn=None) -> Check:
    """(a) today's 5:05 AM chain has completed.

    PASS (and PASS ...) count as finished. INCOMPLETE means a bot did not
    attempt every row, but the Test PC2 refresh did run -- that is finished
    enough to export a list. FAIL / STOPPED / RUNNING / missing are not.
    """
    running = chain_running_check(state_dir, tasklist_fn)
    p = daily_lock_path(day, state_dir)
    lock = read_json_if_exists(p)
    if lock is None:
        return Check("chain_finished", False,
                     "Today's 5:05 AM PC2 Cron Chain has not finished yet "
                     "(there is no daily lock file for today).")
    if lock.get("_unreadable"):
        return Check("chain_finished", False,
                     f"Today's chain lock exists but cannot be read ({lock.get('error')}). "
                     "Not treating the chain as finished.",
                     details=lock)
    result = str(lock.get("result") or "")
    finished = None
    for run in (lock.get("runs") or []):
        finished = run.get("finished") or finished
    when = _fmt_when(finished)
    if result == "RUNNING" or not result:
        extra = ""
        if running.ok:
            extra = " The running lock is gone, but the daily lock was never marked finished."
        return Check("chain_finished", False,
                     f"Today's chain lock still says {result or 'RUNNING'} "
                     f"(run {lock.get('run_id') or '?'}).{extra} Not treating it as finished.",
                     details=lock)
    if result.startswith("PASS") or result == "INCOMPLETE":
        label = "finished INCOMPLETE" if result == "INCOMPLETE" else f"finished with {result}"
        return Check("chain_finished", True,
                     f"Today's 5:05 AM chain {label} at {when} (run {lock.get('run_id') or '?'}).",
                     details={"result": result, "finished": finished, "run_id": lock.get("run_id")})
    return Check("chain_finished", False,
                 f"Today's 5:05 AM chain did not finish successfully "
                 f"(result: {result}, run {lock.get('run_id') or '?'}, at {when}). "
                 "A list will not be sent from that run.",
                 details={"result": result, "run_id": lock.get("run_id")})


def chain_hold_check(day: datetime, state_dir: Path | None = None, tasklist_fn=None) -> Check | None:
    """2026-11-23 (Owner): today's chain is idle in its Auth Cron 9:00 AM clock hold and has opened the
    window for this job: chain.running has dialer_auto_ok, its pid is alive, and its run id is today's.
    None = no open window (the normal (a) checks decide)."""
    info = read_json_if_exists(running_lock_path(state_dir))
    if not info or info.get("_unreadable") or info.get("_not_object") or not info.get("dialer_auto_ok"):
        return None
    rid = str(info.get("run_id") or "")
    if not rid.startswith(f"{day:%Y%m%d}"):
        return None
    try:
        proc = int(info.get("pid") or 0)
    except (TypeError, ValueError):
        proc = 0
    if not proc or not pid_is_alive(proc, tasklist_fn):
        return None
    return Check("chain_hold", True,
                 f"Today's PC2 Cron Chain (pid {proc}, run {rid}) is idle in its Auth Cron 9:00 AM hold: "
                 "PrivateCompany2 and Auth Inhouse are done, and the chain waits for this job before Auth Cron starts.",
                 details={"pid": proc, "run_id": rid, "since": info.get("dialer_auto_ok_since")})


# --------------------------------------------------------------------------- 2026-12-02 the chain on ANOTHER PC
# Owner 12/02 ("we need to make sure thats fixed"): from 12/01 the 5:05 chain runs on Ops Lead's PC (OPS-PC). This PC
# (HUB-PC) sees it only through the PC2 Link mirror (%LOCALAPPDATA%\PC2Link\mirror\<PC>\PC2 Cron Chain\state + logs,
# copied every few seconds while the link is up). On 12/02 the 8:20 0 Pay job looked for a daily lock on THIS PC, never found
# one and gave up at 9:15. Now, when this PC has no chain today but a mirrored PC does, the chain checks read that PC's files -
# only while its link report is fresh (PEER_FRESH_S); a silent link is "can't tell", never "finished". A PID from another PC
# means nothing here, so the link's own 'alive' flag says whether that chain is running. In its 9:00 hold the list is built
# from a copy of the last CLEAN save of Test PC2 (send_LIST_ID_A_snapshot's rule + build): this PC can't refresh and save Test PC2
# while Ops Lead's Excel has it open (Owner 12/02: "8:20 from last save").
LINK_MIRROR_ROOT = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "PC2Link" / "mirror"
PEER_FRESH_S = 600


def peer_sites(mirror_root: Path | None = None, now_ts: float | None = None) -> list[dict]:
    """Every PC mirrored here that has an PC2 Cron Chain state folder: host, label, state/logs dirs, link age, alive."""
    root = Path(mirror_root or LINK_MIRROR_ROOT)
    now_ts = time.time() if now_ts is None else now_ts
    try:
        hosts = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return []
    out = []
    for h in hosts:
        state = h / "PC2 Cron Chain" / "state"
        if not state.is_dir():
            continue
        meta = read_json_if_exists(h / "_link.json") or {}
        try:
            sent = float(meta.get("sent_at") or 0)
        except (TypeError, ValueError):
            sent = 0.0
        out.append({"host": h.name, "label": str(meta.get("label") or h.name), "state_dir": state,
                    "logs_dir": h / "PC2 Cron Chain" / "logs", "sent_at": sent,
                    "age_s": (now_ts - sent) if sent else None, "alive": meta.get("alive") is True})
    return out


def _has_chain_today(day: datetime, state_dir: Path) -> bool:
    if daily_lock_path(day, state_dir).exists():
        return True
    info = read_json_if_exists(running_lock_path(state_dir)) or {}
    return str(info.get("run_id") or "").startswith(f"{day:%Y%m%d}")


def chain_site(day: datetime, state_dir: Path | None = None, mirror_root: Path | None = None,
               now_ts: float | None = None) -> dict | None:
    """None = today's chain is on THIS PC, or has not started anywhere (the original checks decide).
    Else the mirrored PC whose state shows today's chain."""
    if _has_chain_today(day, state_dir or STATE_DIR):
        return None
    for site in peer_sites(mirror_root, now_ts):
        if _has_chain_today(day, site["state_dir"]):
            return site
    return None


def peer_fresh(site: dict) -> bool:
    age = site.get("age_s")
    return age is not None and 0 <= age <= PEER_FRESH_S


def fresh_peer_log_dirs(day: datetime, mirror_root: Path | None = None, now_ts: float | None = None) -> list[Path]:
    """Chain logs of other PCs whose link is fresh and that ran a chain today (send_LIST_ID_A_snapshot reads these too)."""
    return [s["logs_dir"] for s in peer_sites(mirror_root, now_ts)
            if peer_fresh(s) and _has_chain_today(day, s["state_dir"]) and s["logs_dir"].is_dir()]


def peer_log_dirs_for_copy(day: datetime, mirror_root: Path | None = None,
                           now_ts: float | None = None) -> tuple[list[Path], list[dict]]:
    """2026-12-02 (Owner, item 2): the chain logs of every other PC that ran a chain today - quiet link or not - for the
    clean-save rule, plus the sites whose link is quiet (their logs only vouch for what happened before they went quiet;
    see quiet_link_guard)."""
    dirs, quiet = [], []
    for s in peer_sites(mirror_root, now_ts):
        if _has_chain_today(day, s["state_dir"]) and s["logs_dir"].is_dir():
            dirs.append(s["logs_dir"])
            if not peer_fresh(s):
                quiet.append(s)
    return dirs, quiet


def quiet_link_guard(wb_mtime: datetime, quiet: list[dict]) -> str | None:
    """A quiet PC's mirrored logs end at its last report. A Test PC2 save AFTER that is unexplained (a refresh there may have
    started and saved since), so it is never treated as clean. Returns the reason, or None when the save is older."""
    for s in quiet:
        last = datetime.fromtimestamp(s["sent_at"]) if s.get("sent_at") else None
        if last is None or wb_mtime > last:
            when = f"went quiet at {last:%H:%M:%S}" if last else "has not reported"
            return (f"{s['label']}'s link {when} and Test PC2 was saved at {wb_mtime:%H:%M:%S}, after that - can't tell "
                    "whether that save was a clean one")
    return None


def _quiet_peer_refresh_pass(day: datetime, site: dict):
    """The last 'Refresh PASS' today in a quiet PC's mirrored chain logs (datetime), or None."""
    if SNAP is None or not site.get("logs_dir"):
        return None
    try:
        ev = SNAP.refresh_events(day.date(), Path(site["logs_dir"]), ())
    except Exception:  # noqa: BLE001
        return None
    passes = [e[0] for e in ev if e[1] == "pass"]
    return passes[-1] if passes else None


def peer_chain_checks(day: datetime, site: dict) -> tuple[Check, Check, Check | None]:
    """(chain_not_running, chain_finished, chain_hold-or-None) for today's chain on another PC."""
    who = site["label"]
    tag = {"peer": site["host"]}
    if not peer_fresh(site):
        age = site.get("age_s")
        why = (f"Today's chain runs on {who}, but its link has been silent for {int(age // 60)} min"
               if age is not None else f"Today's chain runs on {who}, but its link has not reported")
        why += " - can't tell where the chain is, so not treating it as finished."
        hold = None
        passed = _quiet_peer_refresh_pass(day, site)
        if passed is not None:
            # 2026-12-02 (Owner, item 2): a quiet link still counts when its last report already shows today's refresh
            # PASS - the list is then built from a copy of the last clean save (never a refresh here, and never "the
            # chain finished"); export_from_clean_copy refuses a save made after the link went quiet.
            hold = Check("chain_hold", True,
                         f"{who}'s link is quiet, but its last report shows today's refresh PASSED at {passed:%H:%M:%S}: "
                         "the list is built from a copy of the last clean save (the chain is not treated as finished).",
                         details={**tag, "quiet": True, "refresh_pass": passed.isoformat(timespec="seconds")})
        return (Check("chain_not_running", False, why, details=tag),
                Check("chain_finished", False, why, details=tag), hold)
    info = read_json_if_exists(running_lock_path(site["state_dir"])) or {}
    rid = str(info.get("run_id") or "")
    running_today = rid.startswith(f"{day:%Y%m%d}") and not info.get("_unreadable")
    if running_today and site["alive"]:
        run = Check("chain_not_running", False, f"Today's PC2 Cron Chain is still running on {who} (run {rid}).",
                    details={**tag, "run_id": rid})
    else:
        run = Check("chain_not_running", True, f"No chain is running on {who} (its PC2 Link says so).", details=tag)
    done = chain_finished_check(day, site["state_dir"], tasklist_fn=lambda _pid: site["alive"])
    done = Check(done.name, done.ok, f"{done.reason} [on {who}]", details={**(done.details or {}), **tag})
    hold = None
    if running_today and site["alive"] and info.get("dialer_auto_ok"):
        hold = Check("chain_hold", True,
                     f"Today's PC2 Cron Chain on {who} (run {rid}) is idle in its Auth Cron 9:00 AM hold: PrivateCompany2 and Auth "
                     "Inhouse are done and nothing in it touches Test PC2 until Auth Cron's refresh.",
                     details={**tag, "run_id": rid, "since": info.get("dialer_auto_ok_since")})
    return run, done, hold


def owner_file_locked(workbook: Path) -> bool | None:
    """Excel keeps ~$<name> open while ANY Excel (this PC or one over the share) has the workbook open.
    True = held open, False = no owner file or a leftover nobody holds, None = could not tell."""
    owner = Path(workbook).with_name("~$" + Path(workbook).name)
    try:
        if not owner.exists():
            return False
        with open(owner, "rb"):
            return False
    except PermissionError:
        return True
    except OSError:
        return None


# --------------------------------------------------------------------------- (c) refresh / other Test PC2 work
def refresh_lock_pid(bot_dir: Path) -> int:
    try:
        return int(json.loads((Path(bot_dir) / "logs" / "run.lock").read_text(encoding="utf-8")).get("pid") or 0)
    except Exception:  # noqa: BLE001
        return 0


def refresh_or_bot_check(refresh_lines=None, bot_dir: Path | None = None,
                         tasklist_fn=None, could_not_check: bool = False) -> Check:
    """(c) no PC2 Sheet Refresh (or other Test PC2 work) is running.

    refresh_lines: the list returned by chain.refresh_processes (None = could
    not check, [] = none, otherwise 'pid commandline' lines). Callers that
    already ran the live probe pass the result in; the default live path
    is _live_refresh_lines().
    """
    if could_not_check or refresh_lines is None:
        return Check("no_refresh_or_bot", False,
                     "Could not check whether an PC2 Sheet Refresh is running. "
                     "Treating it as possibly running (will wait and try again).")
    if refresh_lines:
        shown = str(refresh_lines[0])[:200]
        return Check("no_refresh_or_bot", False,
                     f"An PC2 Sheet Refresh is running: {shown}",
                     details={"lines": list(refresh_lines)})
    if bot_dir:
        proc = refresh_lock_pid(Path(bot_dir))
        if proc and pid_is_alive(proc, tasklist_fn):
            return Check("no_refresh_or_bot", False,
                         f"The refresh bot's run.lock names a live process (pid {proc}).",
                         details={"lock_pid": proc})
    return Check("no_refresh_or_bot", True, "No PC2 Sheet Refresh or other Test PC2 bot is running.")


def _live_refresh_lines():
    """Live probe. Returns (lines_or_none, bot_dir). Isolated so tests never call it."""
    import chain
    bot = chain._refresh_bot_dir()
    return chain.refresh_processes(log=None, bot_dir=bot), bot


# --------------------------------------------------------------------------- (b) Test PC2 open / conflict
def rot_workbook_names(rot_names: list[str] | None, workbook_name: str) -> list[str]:
    """Which Running Object Table names refer to this workbook (path or SharePoint URL)."""
    want = workbook_name.lower()
    hits = []
    for n in rot_names or []:
        s = unquote(str(n)).replace("\\", "/").lower()
        if s == want or s.endswith("/" + want):
            hits.append(str(n))
    return hits


def test_pc2_conflict(workbook_path: Path, *, rot_names: list[str] | None = None,
                     com_info: dict | None = None, could_not_check: bool = False,
                     workbook_name: str = WORKBOOK_NAME) -> Check:
    """(b) is Test PC2 in a state that would fight a refresh?

    The 5:05 AM chain leaves Test PC2 open on purpose, and the formula check
    (and the refresh itself) attach to that open book. Blocking whenever the
    book is open would skip almost every morning.

    Blocked when:
      - we cannot tell (fail closed);
      - the book is open AND has unsaved changes (Owner may be editing);
      - the book is open AND Excel is not Ready (busy, a dialog, calculating).

    Not blocked when the book is closed (the existing refresh path will open
    it), or when it is open, Saved, and Ready (the normal leftover state).
    """
    if could_not_check:
        return Check("test_pc2", False,
                     "Could not check whether Test PC2 is open in Excel. "
                     "Treating it as a conflict (will wait and try again).")
    rot_hits = rot_workbook_names(rot_names, workbook_name) if rot_names is not None else []
    info = com_info if com_info is not None else {}
    open_in_com = bool(info.get("open"))
    is_open = open_in_com or bool(rot_hits)
    if not is_open:
        return Check("test_pc2", True,
                     "Test PC2 is not open in Excel. The refresh path will open it if needed.",
                     details={"open": False})
    saved = info.get("saved")
    ready = info.get("ready")
    # Open, but we could not read Saved/Ready (another Excel instance, COM busy).
    if not open_in_com or saved is None or ready is None:
        return Check("test_pc2", False,
                     "Test PC2 appears open in Excel, but its Saved/Ready state could not be read. "
                     "Treating it as a conflict (will wait and try again).",
                     details={"open": True, "rot": rot_hits, "com": info})
    if saved is False:
        return Check("test_pc2", False,
                     "Test PC2 is open in Excel and has unsaved changes. "
                     "A refresh would fight that window's AutoSave, so the job is waiting.",
                     details={"open": True, "saved": False, "ready": ready})
    if ready is False:
        why = info.get("ready_reason") or "Excel is not Ready (busy, a dialog, or still calculating)"
        return Check("test_pc2", False,
                     f"Test PC2 is open but {why}. The job is waiting until Excel is ready.",
                     details={"open": True, "saved": saved, "ready": False, "com": info})
    return Check("test_pc2", True,
                 "Test PC2 is open, saved, and Excel is ready "
                 "(normal after the morning chain -- not treated as a conflict).",
                 details={"open": True, "saved": True, "ready": True, "rot": rot_hits})


def _live_rot_names() -> list[str] | None:
    """Display names from the Running Object Table. None = could not check. Never starts Excel."""
    try:
        import pythoncom
        pythoncom.CoInitialize()
        rot, ctx = pythoncom.GetRunningObjectTable(), pythoncom.CreateBindCtx(0)
        names = []
        for m in rot.EnumRunning():
            try:
                names.append(m.GetDisplayName(ctx, None))
            except Exception:  # noqa: BLE001
                pass
        return names
    except Exception:  # noqa: BLE001
        return None


def _live_com_info(workbook_name: str) -> dict:
    """Read-only: is the book in the active Excel, Saved, Ready? Never starts, saves, or Quits."""
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        try:
            xl = win32com.client.GetActiveObject("Excel.Application")
        except Exception:  # noqa: BLE001
            return {"open": False}
        want = workbook_name
        wb = None
        try:
            count = int(xl.Workbooks.Count)
            for i in range(1, count + 1):
                try:
                    book = xl.Workbooks(i)
                    if str(book.Name) == want:
                        wb = book
                        break
                except Exception:  # noqa: BLE001
                    continue
        except Exception as exc:  # noqa: BLE001
            return {"open": None, "error": f"Workbooks: {type(exc).__name__}: {exc}"}
        if wb is None:
            return {"open": False}
        saved = bool(wb.Saved)
        try:
            ready = bool(xl.Ready)
        except Exception:  # noqa: BLE001
            ready = None
        reason = None
        try:
            state = int(xl.CalculationState)
            if state == 1:
                reason = "Excel is calculating"
                ready = False
        except Exception:  # noqa: BLE001
            state = None
        return {"open": True, "saved": saved, "ready": ready, "calc_state": state,
                "ready_reason": reason, "name": str(wb.Name)}
    except Exception as exc:  # noqa: BLE001
        return {"open": None, "error": f"{type(exc).__name__}: {exc}"}


def live_test_pc2_check(workbook_path: Path, workbook_name: str = WORKBOOK_NAME) -> Check:
    rot = _live_rot_names()
    com = _live_com_info(workbook_name)
    # ROT failed AND COM failed to give a definite answer.
    if rot is None and com.get("open") is None:
        return test_pc2_conflict(workbook_path, could_not_check=True, workbook_name=workbook_name)
    return test_pc2_conflict(workbook_path, rot_names=rot or [], com_info=com,
                            workbook_name=workbook_name)


# --------------------------------------------------------------------------- combine pre-checks
def evaluate_prechecks(
    *,
    dialer_id: str = DIALER_ID,
    now: datetime,
    state_dir: Path,
    workbook: Path,
    workbook_name: str = WORKBOOK_NAME,
    already: Check | None = None,
    chain_run: Check | None = None,
    chain_done: Check | None = None,
    test_pc2: Check | None = None,
    refresh: Check | None = None,
    chain_hold: Check | None = None,
) -> PrecheckResult:
    """Pure combine: callers pass live or mocked Check objects. already/chain/...
    default to None meaning 'run the file-based checks' for already/chain
    (those need no COM); Test PC2 and refresh must be passed in (so a test
    never talks to Excel or to a live process list)."""
    out = PrecheckResult()
    already = already if already is not None else already_sent_today(now, state_dir, dialer_id)
    chain_run = chain_run if chain_run is not None else chain_running_check(state_dir)
    chain_done = chain_done if chain_done is not None else chain_finished_check(now, state_dir)
    if test_pc2 is None or refresh is None:
        raise ValueError("evaluate_prechecks requires test_pc2 and refresh checks "
                         "(pass live results, or mocks in tests)")
    # 2026-11-23: the chain is idle in its 9:00 AM hold and opened the window -> (a) is clear for this job.
    if chain_hold is not None and chain_hold.ok and not (chain_done.ok and chain_run.ok):
        out.hold = True
        chain_done = Check("chain_finished", True,
                           f"Not finished, but in its 9:00 AM hold. {chain_hold.reason}",
                           details={"hold": True, **(chain_hold.details or {})})
        chain_run = Check("chain_not_running", True,
                          "The chain process is up but idle in its 9:00 AM hold (dialer_auto_ok is set on "
                          "chain.running), so this job may refresh and send now.",
                          details={"hold": True, **(chain_hold.details or {})})
    for c in (already, chain_done, chain_run, test_pc2, refresh):
        out.add(c)
    if already.skip:
        out.skip = True
        out.ok = True
        out.reason = already.reason
        return out
    blocked = [c for c in (chain_done, chain_run, test_pc2, refresh) if not c.ok]
    if blocked:
        out.ok = False
        out.reason = " ".join(c.reason for c in blocked)
        return out
    out.ok = True
    out.reason = ("All pre-checks passed (during the chain's 9:00 AM Auth Cron hold)." if out.hold
                  else "All pre-checks passed.")
    return out


def live_prechecks(now: datetime, cfg: dict, state_dir: Path | None = None,
                   tasklist_fn=None, dialer_id: str = DIALER_ID) -> PrecheckResult:
    state_dir = state_dir or STATE_DIR
    workbook = Path(cfg.get("workbook_local_path") or (ROOT.parent / WORKBOOK_NAME))
    name = str(cfg.get("workbook_name") or WORKBOOK_NAME)
    already = already_sent_today(now, state_dir, dialer_id)
    site = chain_site(now, state_dir)
    if site is None:
        chain_run = chain_running_check(state_dir, tasklist_fn)
        chain_done = chain_finished_check(now, state_dir, tasklist_fn)
        chain_hold = chain_hold_check(now, state_dir, tasklist_fn)
    else:
        chain_run, chain_done, chain_hold = peer_chain_checks(now, site)
    test_pc2 = live_test_pc2_check(workbook, name)
    if site is not None and chain_hold is None and test_pc2.ok and not (test_pc2.details or {}).get("open"):
        # 2026-12-02: not open in this PC's Excel - but Ops Lead's Excel may still hold it over the share (owner file).
        held = owner_file_locked(workbook)
        if held is not False:
            test_pc2 = Check("test_pc2", False,
                            ("Test PC2 is open in Excel on another PC" if held else
                             "Could not tell whether Test PC2 is open on another PC") +
                            f" (the chain ran on {site['label']}); this PC can't refresh and save it until it is closed.",
                            details={"open_elsewhere": held})
    try:
        lines, bot = _live_refresh_lines()
        if lines is None:
            refresh = refresh_or_bot_check(refresh_lines=None, could_not_check=True)
        else:
            refresh = refresh_or_bot_check(refresh_lines=lines, bot_dir=bot,
                                           tasklist_fn=tasklist_fn)
    except Exception as exc:  # noqa: BLE001
        refresh = Check("no_refresh_or_bot", False,
                        f"Could not check for a running refresh ({type(exc).__name__}: {exc}). "
                        "Treating it as possibly running.")
    res = evaluate_prechecks(dialer_id=dialer_id, now=now, state_dir=state_dir, workbook=workbook,
                             workbook_name=name, already=already, chain_run=chain_run,
                             chain_done=chain_done, test_pc2=test_pc2, refresh=refresh,
                             chain_hold=chain_hold)
    res.peer = site
    return res


def format_report(result: PrecheckResult, now: datetime, dialer_id: str = DIALER_ID) -> str:
    lines = [
        f"{profile(dialer_id)['report_title']} -- pre-checks",
        f"Time: {now:%A %m/%d/%Y %I:%M %p} CT",
        f"Machine: {os.environ.get('COMPUTERNAME') or socket.gethostname()}",
        "",
    ]
    labels = {
        "already_sent": "Already sent today",
        "chain_finished": "(a) 5:05 chain finished",
        "chain_not_running": "(a) chain not running",
        "test_pc2": "(b) Test PC2 conflict (unsaved or Excel busy)",
        "no_refresh_or_bot": "(c) no refresh or other Test PC2 bot running",
    }
    for c in result.checks:
        flag = "SKIP" if c.skip else ("YES" if c.ok else "NO")
        if c.name == "test_pc2":
            # "conflict?" -- YES means there IS a conflict (check failed)
            flag = "SKIP" if c.skip else ("NO" if c.ok else "YES")
        if c.name == "already_sent":
            flag = "YES" if c.skip else "NO"
        if c.name in ("chain_not_running", "no_refresh_or_bot"):
            # question is "is something running?" -- YES would be a problem
            # the check.ok is "safe to go"; label is the safe condition
            flag = "YES" if c.ok else "NO"
        lines.append(f"  {labels.get(c.name, c.name)}: {flag}")
        lines.append(f"      {c.reason}")
    lines.append("")
    if result.skip:
        lines.append(f"RESULT: SKIP -- {result.reason}")
    elif result.ok and result.hold:
        lines.append("RESULT: READY -- all pre-checks passed (chain idle in its 9:00 AM Auth Cron hold).")
    elif result.ok:
        lines.append("RESULT: READY -- all pre-checks passed.")
    elif result.timed_out:
        lines.append(f"RESULT: TIMED OUT at 9:15 AM CT -- {result.reason}")
    else:
        lines.append(f"RESULT: NOT READY -- {result.reason}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- wait loop
def seconds_until_deadline(now: datetime) -> float:
    dl = now.replace(hour=DEADLINE.hour, minute=DEADLINE.minute, second=0, microsecond=0)
    return (dl - now).total_seconds()


def wait_for_clear(check_fn, *, now_fn=None, sleep_fn=None, retry_seconds: int = RETRY_SECONDS,
                   apply_deadline: bool = True, log=None) -> PrecheckResult:
    """Run check_fn until it is ok or skip, or until 9:15 AM CT.

    apply_deadline False (check-only, or a run that started at or after 9:15):
    one check, no wait, no 'still blocked at 9:15' rewrite.
    """
    now_fn = now_fn or _now
    sleep_fn = sleep_fn or _sleep
    def say(msg):
        if log is not None:
            log(msg)

    result = check_fn()
    if result.skip or result.ok:
        return result
    left = seconds_until_deadline(now_fn())
    if not apply_deadline or left <= 0:
        return result
    while True:
        wait = min(float(retry_seconds), max(left, 0.0))
        say(f"Not ready ({result.reason}) Checking again in {_hms(wait)} (gives up at 9:15 AM CT).")
        sleep_fn(wait)
        result = check_fn()
        if result.skip or result.ok:
            return result
        left = seconds_until_deadline(now_fn())
        if left <= 0:
            result.timed_out = True
            result.reason = ("Still blocked at 9:15 AM CT, so the list was not "
                             f"refreshed or sent. {result.reason}")
            return result


def _hms(seconds: float) -> str:
    s = int(max(0, seconds))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if h:
        return f"{h} hr {m} min"
    if m and s:
        return f"{m} min {s} sec"
    if m:
        return f"{m} min"
    return f"{s} sec"


# --------------------------------------------------------------------------- email (same Bot_Report SMTP the button uses)
def failure_email_text(reason: str, now: datetime, log_path: Path | None = None,
                       dialer_id: str = DIALER_ID) -> tuple[str, str]:
    pr = profile(dialer_id)
    subject = pr["failure_subject"]
    body = (
        f"The {pr['list_name']} list was not sent today "
        f"({now:%A}, {now:%m/%d/%Y}).\n"
        f"\n"
        f"Reason: {reason}\n"
        f"\n"
        f"Nothing was emailed to Ops Lead or Ops Agent. The {pr['button']} button on the "
        f"PC2 Cron Chain panel still works if you want to send the list by hand.\n"
    )
    if log_path:
        body += f"\nLog: {log_path}\n"
    body += f"\nTime: {now:%m/%d/%Y %I:%M %p} CT    Machine: {os.environ.get('COMPUTERNAME', '')}\n"
    return subject, body


def failure_recipients(to=None) -> list[str]:
    """Only Owner and Manager. Company addresses only; the list is hard-coded."""
    wanted = list(to) if to is not None else list(FAILURE_TO)
    return [a for a in wanted if str(a).strip().lower().endswith(COMPANY_DOMAIN)]


# --------------------------------------------------------------------------- Finance Company counts (2026-11-19)
FIN_HEADER = "Finance Company"   # Test PC2 'LIST_ID_A- Delinquent Dialer' column M


def _read_fin_counts(path: Path) -> dict | None:
    """{label: rows} in first-seen (= sheet) order, or None when the file has no Finance Company column."""
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        if FIN_HEADER not in (rd.fieldnames or []):
            return None
        out: dict = {}
        for r in rd:
            k = str(r.get(FIN_HEADER, "")).strip() or "(blank)"
            out[k] = out.get(k, 0) + 1
    return out


def finance_company_counts(csv_path: Path) -> list[tuple[str, int]] | None:
    """Rows per Finance Company for the rows that are actually in the emailed CSV.
    1) Finance Company is in the CSV itself: count it.
    2) It was exported but dropped from the file that is sent (dialer_checks.drop_columns): the raw export minus
       the _REJECTED file (both keep the column) = exactly the rows that were sent.
    None = no Finance Company data (the email then goes without the section)."""
    csv_path = Path(csv_path)
    direct = _read_fin_counts(csv_path)
    if direct is not None:
        return list(direct.items())
    raw = csv_path.with_name(csv_path.stem + "_raw.csv")
    if not raw.exists():
        return None
    allc = _read_fin_counts(raw)
    if allc is None:
        return None
    rej = csv_path.with_name(csv_path.stem + "_REJECTED.csv")
    left = (_read_fin_counts(rej) or {}) if rej.exists() else {}
    return [(k, v - left.get(k, 0)) for k, v in allc.items() if v - left.get(k, 0) > 0]


def auto_list_email_text(d: dict, info: dict, csv_path: Path, rows: int,
                         now: datetime, refreshed: bool = True,
                         counts: list[tuple[str, int]] | None = None) -> tuple[str, str]:
    """(subject, plain-text part). 2026-11-19 Owner: same short body as the panel button - one header line + the Finance Company pivot
    (chain.dialer_email_text); the HTML twin is chain.dialer_email_html."""
    import chain
    return chain.dialer_email_text(d, info, csv_path, rows, now, refreshed, counts=counts)


# --------------------------------------------------------------------------- PrivateCompany4 guard (0 Pay, 2026-11-19)
def privatecompany4_rows(csv_path: Path) -> tuple[int, bool]:
    """(rows whose Finance Company says 'PrivateCompany4', could_verify).

    Looks at the exported CSV and, when Finance Company was dropped from the sent file
    (dialer_checks.drop_columns), at the raw export next to it. could_verify False means
    no file has a Finance Company column, so nothing could be checked."""
    csv_path = Path(csv_path)
    found, verified = 0, False
    for p in (csv_path, csv_path.with_name(csv_path.stem + "_raw.csv")):
        if not p.exists():
            continue
        counts = _read_fin_counts(p)
        if counts is None:
            continue
        verified = True
        found = max(found, sum(n for k, n in counts.items() if "privatecompany4" in str(k).lower()))
    return found, verified


def privatecompany4_guard(dialer_id: str, csv_path: Path) -> None:
    """Raise RuntimeError when a PrivateCompany4-free list (0 Pay) has PrivateCompany4 rows, or cannot be verified."""
    if not profile(dialer_id).get("no_privatecompany4"):
        return
    n, verified = privatecompany4_rows(csv_path)
    if n:
        raise RuntimeError(f"{n:,} 'PrivateCompany4' finance company row(s) are in the {profile(dialer_id)['list_name']} "
                           f"export ({Path(csv_path).name}). PrivateCompany4 must not be on this list, so the list was not sent.")
    if not verified:
        raise RuntimeError(f"Could not verify there is no PrivateCompany4 in {Path(csv_path).name} (no Finance Company "
                           "column in the export), so the list was not sent.")


def _smtp_config(cfg: dict):
    """Read Bot_Report SMTP settings the same way the button does. Never logs the password."""
    import configparser
    prof = {"notify": dict((cfg.get("main_chain") or {}).get("notify") or {})}
    n = prof["notify"]
    path = Path(cfg["command_center"]["hub_dist"]) / n["smtp_config_rel"]
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    return cp["email"], prof


def smtp_send_plain(cfg: dict, to: list[str], subject: str, body: str) -> dict:
    """Same Bot_Report SMTP as the button, no attachment. Refused under tests."""
    if _smtp_plain is not None:
        return _smtp_plain(to, subject, body)
    if under_test():
        raise RuntimeError("real SMTP refused inside the test suite")
    import smtplib
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid
    em, _prof = _smtp_config(cfg)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = em.get("from_email", "bot-report@example.com")
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="example.com")
    msg.set_content(body, cte="base64")
    with smtplib.SMTP(em.get("smtp_host"), int(em.get("smtp_port", "587")), timeout=120) as s:
        if em.get("use_tls", "true").lower() in ("1", "true", "yes", "on"):
            s.starttls()
        s.login(em.get("smtp_user"), em.get("smtp_password"))
        refused = s.send_message(msg) or {}
    return {"from": msg["From"], "message_id": msg["Message-ID"],
            "refused": sorted(refused),
            "accepted": [a for a in to if a not in refused]}


def smtp_send_attach(cfg: dict, to: list[str], cc: list[str], subject: str,
                     body: str, attach: Path, html: str | None = None) -> dict:
    """Same path as chain._smtp_deliver (Bot_Report SMTP + the CSV). Refused under tests."""
    if _smtp_attach is not None:
        return _smtp_attach(to, cc, subject, body, attach, **({"html": html} if html else {}))
    if under_test():
        raise RuntimeError("real SMTP refused inside the test suite")
    import chain
    prof = {"notify": dict((cfg.get("main_chain") or {}).get("notify") or {})}
    return chain._smtp_deliver(cfg, prof, to, subject, body, Path(attach), cc=cc, html=html)


def send_did_not_send(cfg: dict, reason: str, now: datetime, log: Log,
                      log_path: Path | None = None, dialer_id: str = DIALER_ID) -> dict | None:
    to = failure_recipients()
    subject, body = failure_email_text(reason, now, log_path or getattr(log, "path", None), dialer_id)
    if not to:
        log("WARN  No failure-email recipients left -- the 'did not send' note was not emailed.")
        return None
    try:
        rec = smtp_send_plain(cfg, to, subject, body)
        log(f"Sent the 'did not send' note to {', '.join(rec.get('accepted') or to)}: {subject}")
        return rec
    except Exception as exc:  # noqa: BLE001
        log(f"WARN  Could not send the 'did not send' note ({type(exc).__name__}: {exc})")
        return None


def send_list_email(cfg: dict, d: dict, info: dict, csv_path: Path, run_id: str,
                    now: datetime, log: Log, refreshed: bool = True,
                    state_dir: Path | None = None) -> dict:
    """Email the exported CSV to the same To/CC the button uses. Writes the same
    receipt file the already-sent check looks at. Raises on failure (caller
    turns that into a 'did not send' note)."""
    import chain
    ec = chain.dialer_email_cfg(cfg)
    if not ec.get("enabled"):
        raise RuntimeError("dialer_email.enabled is false -- nothing was emailed")
    to, cc, bad = chain.dialer_email_recipients(ec)
    if bad:
        log(f"WARN  Dropped non-company recipient(s) {bad}")
    if not to:
        raise RuntimeError("nobody is left on the dialer email list -- nothing was emailed")
    chain.dialer_final_phone_gate(d, csv_path)
    privatecompany4_guard(d["id"], csv_path)
    rows, _head = chain.csv_data_rows(csv_path)
    want = int(info.get("rows") or 0)
    if rows <= 0:
        raise RuntimeError(f"{Path(csv_path).name} has 0 data rows -- nothing was emailed")
    if rows != want:
        raise RuntimeError(f"{Path(csv_path).name} has {rows:,} rows but the export "
                           f"check counted {want:,} -- nothing was emailed")
    counts = None
    try:   # a bonus section: any problem leaves it out and the list email goes exactly as before
        counts = finance_company_counts(csv_path)
        if counts and sum(n for _k, n in counts) != rows:
            log(f"WARN  Finance Company section left out: its counts ({sum(n for _k, n in counts):,}) do not match the {rows:,} rows sent")
            counts = None
    except Exception as exc:  # noqa: BLE001
        counts = None
        log(f"WARN  Finance Company section left out ({type(exc).__name__}: {exc})")
    if counts:   # 2026-11-25 Owner: Store 3, Store 2, Store 1, CHECK, PrivateCompany3, PrivateCompany4, (blank) last - same as the button
        counts = sorted(counts, key=chain.dialer_fin_sort_key)
    subject, body = auto_list_email_text(d, info, csv_path, rows, now, refreshed, counts)
    html_body = chain.dialer_email_html(d, info, csv_path, rows, now, counts=counts)
    rec = {"run_id": run_id, "dialer_id": d["id"], "to": to, "cc": cc,
           "subject": subject, "attachment": Path(csv_path).name,
           "attachment_path": str(csv_path), "sha256": chain._sha256(Path(csv_path)),
           "rows": rows, "finance_company_counts": dict(counts) if counts else None,
           "test_only": bool(ec.get("test_only_to")),
           "sent_at": now.isoformat(timespec="seconds"),
           "sent_by_pc": socket.gethostname(), "auto": True}
    dest_dir = state_dir or STATE_DIR
    sdir = shared_dir(dest_dir, cfg)
    # 2026-12-02 (Owner, plan item 1): one sender at a time across both PCs, and look again right before SMTP.
    # SS.AlreadySent / SS.SendBlocked = nothing was emailed (the caller reports it).
    with SS.send_lock(sdir, d["id"], now, run_id):
        SS.check_not_sent(sdir, d["id"], now, already_sent_receipts(now, dest_dir, d["id"], shared=False))
        rec.update(smtp_send_attach(cfg, to, cc, subject, body, Path(csv_path), html=html_body))
        try:
            dest_dir.mkdir(exist_ok=True)
            dest = dest_dir / f"dialer_email_{d['id']}_{run_id}.json"
            dest.write_text(json.dumps(rec, indent=1), encoding="utf-8")
            rec["_path"] = str(dest)
        except OSError as exc:
            log(f"WARN  Could not write the email receipt ({exc})")
        if SS.record(sdir, d["id"], rec, run_id) is None and SS.counts_as_sent(rec):
            log("WARN  Could not copy the receipt into the shared sent-today record (the other PC may not see this send)")
    if not rec.get("accepted"):
        raise RuntimeError(f"the server refused every recipient {rec.get('refused')}")
    log(f"EMAILED {rows:,} rows ({Path(csv_path).name}) to {', '.join(rec['accepted'])}"
        + ("  [TEST - test_only_to]" if rec.get("test_only") else ""))
    return rec


# --------------------------------------------------------------------------- refresh + export (no panel confirm)
class AutoStop(Exception):
    """The auto job stopped before sending. The message is plain English for the note."""


class HoldClosed(Exception):
    """The chain's 9:00 AM hold window closed (or another auto job has it) before this job took it. Nothing ran."""


def take_hold_lock(chain_mod, run_id: str, dialer_id: str, label: str, tasklist_fn=None) -> Path:
    """During the chain's 9:00 AM hold: write state\\dialer_auto.running FIRST, then re-read chain.running.
    The chain clears dialer_auto_ok before it looks for this file, so if the flag is still there now the chain
    will wait for us. Raises HoldClosed (and removes our file) when the window is gone. chain.running is
    never written by this job."""
    p = Path(chain_mod.dialer_auto_lock_path())
    have = read_json_if_exists(p)
    if have and not have.get("_unreadable"):
        try:
            other = int(have.get("pid") or 0)
        except (TypeError, ValueError):
            other = 0
        if other and other != os.getpid() and pid_is_alive(other, tasklist_fn):
            raise HoldClosed(f"another dialer auto-send holds {p.name} (pid {other}, run {have.get('run_id')})")
    chain_mod.write_state_json(p, {"pid": os.getpid(), "run_id": run_id, "dialer_id": dialer_id,
                                   "dialer_label": label, "started": _now().isoformat(timespec="seconds"),
                                   "why": "0 Pay auto-send during the chain's 9:00 AM Auth Cron hold"})
    info = read_json_if_exists(Path(chain_mod.RUNNING_FILE)) or {}
    try:
        cpid = int(info.get("pid") or 0)
    except (TypeError, ValueError):
        cpid = 0
    if not (info.get("dialer_auto_ok") and cpid and pid_is_alive(cpid, tasklist_fn)):
        release_hold_lock(p)
        raise HoldClosed("the chain's 9:00 AM hold window closed before the refresh could start")
    return p


def release_hold_lock(p: Path) -> None:
    """Remove state\\dialer_auto.running only if this process wrote it."""
    try:
        info = json.loads(Path(p).read_text(encoding="utf-8"))
        if int(info.get("pid") or 0) == os.getpid():
            Path(p).unlink()
    except Exception:  # noqa: BLE001
        pass


def run_refresh_and_export(cfg: dict, log: Log, run_id: str, run_dir: Path,
                           dialer_id: str = DIALER_ID, hold: bool = False) -> tuple[dict, dict]:
    """Same path as the dialer's panel button: full refresh, then formula check, then export.
    Does NOT wait for a panel OK. Raises AutoStop with a plain-English reason.
    hold=True (2026-11-23): the chain is idle in its 9:00 AM hold and keeps chain.running; this job takes
    state\\dialer_auto.running instead (take_hold_lock) and may raise HoldClosed before anything runs."""
    import chain
    pr = profile(dialer_id)
    d = chain.dialer_cfg(cfg, dialer_id)
    clog = chain.ChainLog(log.path)
    flags = {"auto_LIST_ID_A": True, "refresh": True, "dialer_id": dialer_id, "chain_hold": bool(hold),
             "user": os.environ.get("USERNAME"), "host": os.environ.get("COMPUTERNAME")}
    status = chain.ChainStatus(run_id, "auto_LIST_ID_A", False, log.path, flags)
    status.data.update(dialer_id=d["id"], dialer_label=d["label"],
                       privatecompany7_list_id=d.get("privatecompany7_list_id"), privatecompany7_list_name=d.get("privatecompany7_list_name"))
    status.publish = False
    hold_lock = None
    try:
        if hold:
            hold_lock = take_hold_lock(chain, run_id, dialer_id, d["label"])
            log(f"Took {hold_lock.name} (the chain keeps chain.running and waits for this job before Auth Cron).")
        else:
            chain.take_running_lock(clog, run_id)
        status.set_plan([
            (f"{dialer_id}_refresh", f"Refresh Test PC2 before {d['label']}"),
            (f"{dialer_id}_formulas", "Formula check (Keep filter) after refresh"),
            (f"{dialer_id}_export", f"Export '{d['sheet']}' to CSV + row checks"),
        ])
        log(f"Refresh START (same path as the {pr['button']} button, no panel confirmation).")
        try:
            chain.run_refresh_resilient(
                cfg, clog, status, f"{dialer_id}_refresh",
                f"Refresh Test PC2 before {d['label']}", False, allow_resume=False)
        except Exception as exc:  # noqa: BLE001
            raise AutoStop(f"The Test PC2 refresh failed: {_plain(exc)}") from exc
        log("Refresh finished. Running the formula check before export.")
        fc = chain.check_key_formulas(clog, run_dir / f"key_formulas_after_refresh_{run_id}.json")
        if not fc.get("ok"):
            probs = "; ".join(str(x) for x in (fc.get("problems") or ["formula check failed"]))
            raise AutoStop("The formula check failed after the refresh "
                           f"({probs}). The list was not exported or sent. "
                           "The BB=\"Keep\" filter and the other key formulas must be intact.")
        log('Formula check OK: PC2 1 + Dialer!A2 has BB="Keep"; BOB BD/BE present.')
        try:
            export = chain.export_sheet(cfg, clog, status, d, run_dir)
            info = chain.dialer_review(d, export, clog, status)
        except Exception as exc:  # noqa: BLE001
            raise AutoStop(f"The {pr['short']} export failed: {_plain(exc)}") from exc
        rows = int(info.get("rows") or 0)
        if rows <= 0:
            raise AutoStop(f"The {pr['short']} export had 0 data rows, so the list was not sent.")
        try:
            privatecompany4_guard(dialer_id, Path(export["csv"]))
        except RuntimeError as exc:
            raise AutoStop(_plain(exc)) from exc
        log(f"Export OK: {rows:,} rows at {export.get('csv')}")
        status.finish("PASS (exported, email is the wrapper's job)", "")
        return export, info
    except HoldClosed:
        raise
    except AutoStop:
        try:
            status.finish("FAIL", "auto-send stopped")
        except Exception:  # noqa: BLE001
            pass
        raise
    except chain.ChainStop as exc:
        try:
            status.finish("FAIL", str(exc))
        except Exception:  # noqa: BLE001
            pass
        raise AutoStop(_plain(exc)) from exc
    finally:
        try:
            if hold_lock is not None:
                release_hold_lock(hold_lock)
            elif not hold:
                chain.release_running_lock()
        except Exception:  # noqa: BLE001
            pass


def export_from_clean_copy(cfg: dict, log: Log, run_dir: Path, dialer_id: str, site: dict,
                           now_fn=None, sleep_fn=None, intro: str | None = None) -> tuple[dict, dict, dict]:
    """2026-12-02: today's chain is in its 9:00 hold on another PC (site), whose Excel has Test PC2 open - this PC can't
    refresh or save it. Build the list from a COPY of the last CLEAN save instead (send_LIST_ID_A_snapshot: a refresh passed
    with 'Formula check OK' and Test PC2 was saved by/after it; two OS copies with the same SHA), then the button's own
    row checks + dialer review. Never opens Excel, never writes Test PC2. Raises AutoStop with a plain reason."""
    now_fn = now_fn or _now
    sleep_fn = sleep_fn or _sleep
    pr = profile(dialer_id)
    if SNAP is None:
        raise AutoStop(f"Today's chain runs on {site['label']}, and the copy-and-build code "
                       f"({SNAPSHOT_DIR}\\send_LIST_ID_A_snapshot.py) could not be loaded, so the list was not built.")
    wb = Path(cfg.get("workbook_local_path") or (ROOT.parent / WORKBOOK_NAME))
    if not wb.is_file():
        raise AutoStop(f"Test PC2 is not at {wb} on this PC, so the list could not be built from a copy.")
    log(intro or (f"Today's chain runs on {site['label']} and is in its 9:00 AM hold; its Excel has Test PC2 open, so this PC "
                  f"builds the {pr['short']} list from a copy of the last clean save (no refresh here)."))
    extra_logs = [site["logs_dir"]] if site.get("logs_dir") else []
    for attempt in range(1, 4):
        day = now_fn().date()
        mtime = datetime.fromtimestamp(wb.stat().st_mtime).replace(microsecond=0)
        ok, why, snap = SNAP.clean_save(SNAP.refresh_events(day, LOG_DIR, extra_logs), mtime)
        guard = quiet_link_guard(mtime, [site]) if (ok and site.get("host") and not peer_fresh(site)) else None
        if guard:                                      # 2026-12-02: a quiet link's logs can't vouch for a later save
            ok, why = False, guard
        log(("CLEAN SAVE: " if ok else "NOT CLEAN: ") + why)
        if not ok:
            raise AutoStop(f"The last save of Test PC2 is not a clean one ({why}), so the {pr['short']} list was "
                           "not built or sent.")
        tmp = Path(tempfile.mkdtemp(prefix=f"auto_{dialer_id}_"))
        try:
            try:
                copy = SNAP.stable_copy(wb, tmp)
            except SNAP.CopyNotReady as exc:
                if attempt >= 3:
                    raise AutoStop(f"Could not take a whole copy of Test PC2 ({exc}).") from exc
                log(f"Copy not ready ({exc}) - trying again in 60 s.")
                sleep_fn(60)
                continue
            log(f"Copied Test PC2 ({copy.stat().st_size:,} bytes; two copies match).")
            try:
                csv_path, info = SNAP.build_csv(copy, run_dir, cfg, log, dialer_id=dialer_id)
            except Exception as exc:  # noqa: BLE001
                raise AutoStop(f"Building the {pr['short']} list from the copy failed: {_plain(exc)}") from exc
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        rows = int(info.get("rows") or 0)
        if rows <= 0:
            raise AutoStop(f"The {pr['short']} list built from the copy had 0 data rows, so it was not sent.")
        try:
            privatecompany4_guard(dialer_id, Path(csv_path))
        except RuntimeError as exc:
            raise AutoStop(_plain(exc)) from exc
        snap = dict(snap, chain_pc=site["label"], note=(
            f"Built from a copy of the last clean Test PC2 save while today's chain on {site['label']} held the "
            "workbook (auto_LIST_ID_A + send_LIST_ID_A_snapshot)"))
        log(f"Export OK: {rows:,} rows at {csv_path}")
        return {"csv": str(csv_path), "rows": rows, "rejected": info.get("rejected")}, info, snap
    raise AutoStop("Could not take a whole copy of Test PC2.")


def late_clean_copy(cfg: dict, log: Log, run_dir: Path, dialer_id: str, first: PrecheckResult, once_fn,
                    now_fn=None, sleep_fn=None, retry_seconds: int = RETRY_SECONDS, until: dt_time = LATE_UNTIL):
    """2026-12-02 (Owner, item 2): past 9:15 and still blocked (the chain still holds Test PC2) -> keep trying instead of
    giving up. Each try: the pre-checks again (already sent -> skip; workbook free -> the normal refresh path), else a list
    from a COPY of the last clean save. Returns ("skip", res) / ("ready", res) / ("export", (export, info, snap)).
    Raises AutoStop with the last reason at `until` (11:00)."""
    now_fn = now_fn or _now
    sleep_fn = sleep_fn or _sleep
    res = first
    last = res.reason
    while True:
        if res.skip:
            return "skip", res
        if res.ok:
            return "ready", res
        site = res.peer or {"label": "this PC", "logs_dir": None}
        try:
            out = export_from_clean_copy(
                cfg, log, run_dir, dialer_id, site, now_fn=now_fn, sleep_fn=sleep_fn,
                intro=(f"KEEP TRYING (past 9:15, the pre-checks still say not ready): building the list from a copy of "
                       f"the last clean Test PC2 save instead (today's chain: {site['label']})."))
            return "export", out
        except AutoStop as exc:
            last = str(exc)
        now = now_fn()
        stop_at = now.replace(hour=until.hour, minute=until.minute, second=0, microsecond=0)
        left = (stop_at - now).total_seconds()
        if left <= 0:
            raise AutoStop(f"Kept trying past 9:15 until {until:%I:%M} AM CT and the list still could not be built: {last}")
        wait = min(float(retry_seconds), left)
        log(f"Not yet ({last}) - trying again in {_hms(wait)} (keeps trying until {until.hour}:{until.minute:02d} AM CT).")
        sleep_fn(wait)
        res = once_fn()


def _plain(exc) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:400]


# --------------------------------------------------------------------------- orchestration
def auto_already_done(day: datetime, state_dir: Path | None = None, dialer_id: str = DIALER_ID) -> dict | None:
    """If today's auto job already finished (sent, skipped, or 'did not send'), return that state."""
    prev = load_auto_state(day, state_dir, dialer_id)
    if not prev or prev.get("unreadable"):
        return None
    if prev.get("result") in ("SENT", "SKIPPED_ALREADY_SENT", "DID_NOT_SEND"):
        return prev
    return None


def run_check_only(cfg: dict, log: Log, now: datetime, dialer_id: str = DIALER_ID) -> int:
    result = live_prechecks(now, cfg, dialer_id=dialer_id)
    report = format_report(result, now, dialer_id)
    for line in report.splitlines():
        log(line)
    log("Check-only: nothing was refreshed or emailed.")
    return 0



def closed_day_skip_message(now: datetime) -> str | None:
    """Return a skip message on Sunday; None means Monday-Saturday may proceed.

    Isolated so tests can evaluate the guard with a mock date without sending
    email or refreshing anything.
    """
    if now.weekday() == 6:  # Sunday
        return "Sunday -- the auto-send only runs Monday to Saturday. Nothing sent."
    return None


def run(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Dialer Monday-Saturday auto-send (default: 0 Pay Dialer, PrivateCompany7 list LIST_ID_B)")
    ap.add_argument("--dialer-id", default=DEFAULT_AUTO_DIALER, choices=sorted(PROFILES),
                    help="which dialer list to send (default zero_pay; LIST_ID_A is delinquent_LIST_ID_A)")
    ap.add_argument("--check-only", action="store_true",
                    help="run the pre-checks once, print them, start nothing, send nothing")
    ap.add_argument("--no-email", action="store_true",
                    help="full refresh + export + formula check, send nothing")
    args = ap.parse_args(argv)
    dialer_id = args.dialer_id
    pr = profile(dialer_id)

    now = _now()
    run_id = now.strftime("%Y%m%d_%H%M%S")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"{pr['log_prefix']}{run_id}.log"
    log = Log(log_path)
    rc = 1
    try:
        log("=" * 72)
        log(pr["title"])
        log(f"Run {run_id}   {now:%A %m/%d/%Y %I:%M %p} CT   "
            f"{os.environ.get('USERNAME')} on {os.environ.get('COMPUTERNAME')}")
        log(f"Dialer: {dialer_id} ({pr['list_name']})   Flags: check_only={args.check_only}  no_email={args.no_email}")
        log(f"Log: {log_path}")
        log("=" * 72)

        try:
            import chain
            cfg = chain.load_config()
        except Exception as exc:  # noqa: BLE001
            log(f"Could not load chain config: {type(exc).__name__}: {exc}")
            if args.check_only or args.no_email:
                return 1
            # Last-ditch: try to send a did-not-send if we can load any config.
            try:
                cfg = {}
                import chain as _c
                cfg = _c._email_cfg_fallback()
                send_did_not_send(cfg, f"The auto job could not start ({_plain(exc)}).",
                                  now, log, log_path, dialer_id)
            except Exception:  # noqa: BLE001
                pass
            return 1

        if args.check_only:
            return run_check_only(cfg, log, now, dialer_id)

        # Sunday: the scheduled task should not fire. If it does, skip quietly.
        # Monday-Saturday may run (weekday() 0-5). Sunday is weekday() == 6.
        skip_msg = closed_day_skip_message(now)
        if skip_msg:
            log(skip_msg)
            return 0

        # A second scheduled start the same day must not send again.
        if not args.no_email:
            prev = auto_already_done(now, STATE_DIR, dialer_id)
            if prev:
                log(f"This auto job already finished today ({prev.get('result')} at "
                    f"{_fmt_when(prev.get('at'))}). Nothing more to do.")
                return 0

        def _once() -> PrecheckResult:
            return live_prechecks(_now(), cfg, dialer_id=dialer_id)

        def _wait_and_report() -> PrecheckResult:
            res = wait_for_clear(_once, now_fn=_now, sleep_fn=_sleep,
                                 apply_deadline=seconds_until_deadline(_now()) > 0, log=log)
            for line in format_report(res, _now(), dialer_id).splitlines():
                log(line)
            return res

        def _stop_rc(res: PrecheckResult) -> int | None:
            """None = go ahead; else the exit code after the skip / did-not-send handling."""
            if res.skip:
                if not args.no_email:
                    write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "SKIPPED_ALREADY_SENT",
                                           "reason": res.reason, "at": _now().isoformat(timespec="seconds"),
                                           "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
                log("SKIP: today's list was already sent. No refresh, no email, no 'did not send' note.")
                return 0
            if not res.ok:
                reason = res.reason
                log(f"NOT SENDING: {reason}")
                if not args.no_email:
                    send_did_not_send(cfg, reason, _now(), log, log_path, dialer_id)
                    write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "DID_NOT_SEND",
                                           "reason": reason, "at": _now().isoformat(timespec="seconds"),
                                           "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
                else:
                    log("--no-email: the 'did not send' note was also not emailed.")
                return 1
            return None

        result = _wait_and_report()
        run_dir = EXPORT_DIR / f"{run_id}_{dialer_id}_auto"
        late = None
        if (dialer_id in LATE_CLEAN_COPY_DIALERS and not result.ok and not result.skip
                and _now().time() >= DEADLINE and _now().time() < LATE_UNTIL):
            # 2026-12-02 (Owner, item 2): do not give up at 9:15 - keep trying from the last clean save until 11:00
            run_dir.mkdir(parents=True, exist_ok=True)
            try:
                kind, val = late_clean_copy(cfg, log, run_dir, dialer_id, result, _once, now_fn=_now, sleep_fn=_sleep)
            except AutoStop as exc:
                result.reason = str(exc)
            else:
                if kind == "export":
                    late = val
                else:
                    result = val
        if late is None:
            stop = _stop_rc(result)
            if stop is not None:
                return stop

        # Ready. Re-check once more after taking the running lock, in case something started.
        run_dir.mkdir(parents=True, exist_ok=True)
        snap = None
        try:
            hold_tries = 0
            if late is not None:                               # built from the clean copy after 9:15
                export, info, snap = late
            while late is None:
                if result.hold and result.peer is not None:     # 2026-12-02: the chain's hold is on another PC
                    export, info, snap = export_from_clean_copy(cfg, log, run_dir, dialer_id, result.peer)
                    break
                try:
                    export, info = run_refresh_and_export(cfg, log, run_id, run_dir, dialer_id, hold=result.hold)
                    break
                except HoldClosed as exc:
                    hold_tries += 1
                    log(f"Not refreshing in the chain's 9:00 AM hold: {exc}. Nothing ran; waiting the normal way.")
                    if hold_tries >= 3:
                        raise AutoStop(f"The chain's 9:00 AM hold window kept closing ({exc}).") from exc
                    result = _wait_and_report()
                    stop = _stop_rc(result)
                    if stop is not None:
                        return stop
        except AutoStop as exc:
            reason = str(exc)
            log(f"NOT SENDING: {reason}")
            if not args.no_email:
                send_did_not_send(cfg, reason, _now(), log, log_path, dialer_id)
                write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "DID_NOT_SEND",
                                       "reason": reason, "at": _now().isoformat(timespec="seconds"),
                                       "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
            else:
                log("--no-email: the 'did not send' note was also not emailed.")
            return 1
        except Exception as exc:  # noqa: BLE001
            reason = f"The auto job hit an unexpected error ({type(exc).__name__}): {_plain(exc)}"
            log(f"CRASHED: {reason}")
            for ln in traceback.format_exc().splitlines():
                log("   " + ln)
            if not args.no_email:
                send_did_not_send(cfg, reason, _now(), log, log_path, dialer_id)
                write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "DID_NOT_SEND",
                                       "reason": reason, "at": _now().isoformat(timespec="seconds"),
                                       "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
            return 1

        if args.no_email:
            log(f"Refresh and export finished ({info.get('rows'):,} rows at {export.get('csv')}).")
            log("--no-email: nothing was emailed (no list, no 'did not send' note).")
            write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "NO_EMAIL_OK",
                                   "rows": info.get("rows"), "csv": export.get("csv"),
                                   "at": _now().isoformat(timespec="seconds"),
                                   "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
            return 0

        try:
            rec = send_list_email(cfg, chain.dialer_cfg(cfg, dialer_id), info,
                                  Path(export["csv"]), run_id, _now(), log, refreshed=True)
        except SS.AlreadySent as exc:   # 2026-12-02: the other PC (or the button) sent it while this job was building
            log(f"SKIPPED: {exc}")
            write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "SKIPPED_ALREADY_SENT",
                                   "reason": str(exc), "at": _now().isoformat(timespec="seconds"),
                                   "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
            return 0
        except Exception as exc:  # noqa: BLE001
            reason = f"The list was exported but the email failed: {_plain(exc)}. The CSV is still at {export.get('csv')}."
            log(f"NOT SENDING (email failed): {reason}")
            send_did_not_send(cfg, reason, _now(), log, log_path, dialer_id)
            write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "DID_NOT_SEND",
                                   "reason": reason, "at": _now().isoformat(timespec="seconds"),
                                   "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
            return 1

        if snap and rec.get("_path"):
            try:
                rp = Path(rec["_path"])
                j = json.loads(rp.read_text(encoding="utf-8"))
                j["snapshot"] = snap
                rp.write_text(json.dumps(j, indent=1), encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                log(f"WARN  Could not add the copy note to the receipt ({type(exc).__name__}: {exc})")
        write_auto_state(now, {"date": f"{now:%Y-%m-%d}", "result": "SENT",
                               "rows": rec.get("rows"), "to": rec.get("accepted"),
                               "receipt": rec.get("_path"),
                               "at": _now().isoformat(timespec="seconds"),
                               "run_id": run_id, "log": str(log_path)}, dialer_id=dialer_id)
        log(f"DONE: the {pr['short']} list was emailed.")
        return 0
    finally:
        log.close()


if __name__ == "__main__":
    raise SystemExit(run())
