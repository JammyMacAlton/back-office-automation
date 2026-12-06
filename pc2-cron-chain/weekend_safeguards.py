#!/usr/bin/env python3
"""
PC2 Cron Chain - WEEKEND SAFEGUARDS (2026-10-15, Owner).  Stdlib only.  No dependency on Grok Bot or any other service.

Shared by weekend.py (the run) and weekend_watchdog.py (the 10-minute checker):
  * atomic_write            temp file + os.replace, never raises
  * WHAT_HAPPENED writer    plain-English file, rewritten on EVERY exit path (pass / fail / stop / crash / interrupted)
  * diagnose                maps a failure message to "what it means + what to do"
  * cleanup helpers         stale flags removed only when no live chain process owns them; practice locks reset by RENAMING;
                            live locks are never reset by anything in here
Nothing here kills, restarts or starts a process, and nothing touches Excel or Chrome.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import chain as C

SUPPORT_EMAIL = "owner@example.com"


# ----------------------------------------------------------------------------- atomic file writes
def atomic_write(path: Path, text: str, retries: int = 4) -> bool:
    """Write <path> via a temp file in the same folder, then os.replace. OneDrive/AV can hold a file for a moment, so
    retry a few times. Never raises; returns True when the file is in place."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    for attempt in range(retries):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
            return True
        except OSError:
            time.sleep(0.2 * (attempt + 1))
    try:
        tmp.unlink()
    except OSError:
        pass
    return False


def atomic_write_json(path: Path, obj) -> bool:
    return atomic_write(path, json.dumps(obj, indent=2, default=str))


# ----------------------------------------------------------------------------- where the file goes
def what_happened_paths(live: bool, run_dir: Path | None, owner: bool = True) -> list[Path]:
    """The 'latest' file next to chain.py (live and practice never overwrite each other) plus a copy in the run folder.
    A run that never became the owner (refused: another run alive / daily lock already passed) writes ONLY its own
    run-folder copy, so it can never overwrite the real run's explanation."""
    out = []
    if owner:
        out.append(C.STATE_DIR.parent / ("WHAT_HAPPENED.txt" if live else "WHAT_HAPPENED_PRACTICE.txt"))
    if run_dir is not None:
        out.append(Path(run_dir) / "WHAT_HAPPENED.txt")
    return out


def write_what_happened(text: str, live: bool, run_dir: Path | None, owner: bool = True) -> list[Path]:
    done = []
    for p in what_happened_paths(live, run_dir, owner):
        if atomic_write(p, text):
            done.append(p)
    return done


# ----------------------------------------------------------------------------- failure message -> meaning + next step
# (regex on the lower-cased message, short headline, [steps for Owner])
CAUSES: list[tuple[str, str, list[str]]] = [
    (r"incomplete: .*never attempted", "A bot FINISHED and said it succeeded, but part of its list was never attempted (it lost its browsers or stalled and "
     "threw away the rest of its queue). The chain does not call that a pass.",
     ["Open the COMPLETE csv named in the report and compare it with the export csv: the loans missing from it were NOT worked.",
      "Find out what closed the bot's Chrome windows (the usual cause: another Command Center bot finishing - its cleanup closes every chromedriver on the PC).",
      "Re-run just the missing loans by hand (the bots skip loans already attempted today). Do NOT use --override-lock for this - run the bot from Command Center "
      "with the missing loans in a CSV, and do not start any other Command Center bot while it works."]),
    (r"no longer running", "The run's process is gone but the run never finished: it was killed, crashed hard, or the PC rebooted / lost power.",
     ["First check whether a BOT is still running by itself: Task Manager > Details > python running bot_job_runner.py. If so, leave it and let it finish.",
      "Check Excel: is Test PC2 open, responding, and when was it last saved? If the PC rebooted, open the workbook and let it finish loading.",
      "If nothing is running, start the weekend chain again (run_weekend.bat). It resumes: finished steps are skipped, a bot that started but did not finish is NOT restarted."]),
    (r"stalled", "The run's process is alive but has recorded nothing for a long time.",
     ["Open the last lines of the chain log. A bot wait logs every 5 minutes and a refresh takes about 18, so silence this long is not normal.",
      "Check Task Manager: Excel 'Not responding'? a bot still working? Nothing is killed automatically - you decide.",
      "Closing the chain's console window ends the chain safely (it writes this file) but does not kill a running bot."]),
    (r"no weekend run started", "No weekend run started at the scheduled time.",
     ["Check the 'PC2 Cron Chain Weekend' task in Task Scheduler (enabled? last run result?) and that the PC was on and awake.",
      "Start it by hand if you still want today's run: run_weekend.bat."]),
    (r"pause\.flag", "A Pause was left switched on (state\\pause.flag), so the unattended run refused to start.",
     ["Open the chain panel and press Resume, or delete the file state\\pause.flag.",
      "Then start the weekend chain again (panel button 'Weekend Chain' or run_weekend.bat). Nothing was refreshed or started."]),
    (r"daily lock", "The weekend chain already ran (and passed) today, so a second run was refused on purpose.",
     ["Nothing is wrong and nothing needs doing. Only run again if you really want to: Owner can add --override-lock."]),
    (r"already (?:been )?started earlier today|never restarts a bot", "A bot was already started earlier today and did not finish cleanly; "
     "the chain will never restart a bot by itself (it could double-work the same loans).",
     ["Open that bot's results (the *_complete.csv / runner log in the exports folder named in the report) and decide whether it finished.",
      "If it did, leave it. If it did not, Owner runs again with --override-lock after checking what it already did."]),
    (r"input check", "The CSV for a bot looked wrong (too many / too few rows, or too many rejected rows), so nothing was sent to the bot.",
     ["Open the export CSV and the *_REJECTED.csv named in the report: look for a wrong sheet, blank column or NF values.",
      "Fix the sheet (or the limits in config.json -> profiles.weekend.input_checks) and run again."]),
    (r"data gate|today's data is not all there", "The refresh finished but today's data was not all in the workbook, so nothing was exported.",
     ["Look at the refresh bot's log (PC2 Sheet Refresh Bot folder) and the 'DATA GATE FAILED' line in the chain log.",
      "Fix the cause (usually a source download that failed), then run again."]),
    (r"not responding|hung", "Excel was frozen (not responding).",
     ["Wait about 10 minutes. If Excel is still frozen, close it, reopen the Test PC2 workbook from OneDrive and let it finish loading.",
      "Then run the weekend chain again."]),
    (r"did not finish within", "A bot ran longer than its time limit. The chain stopped waiting but did NOT kill the bot.",
     ["The bot may STILL BE RUNNING: look in Task Manager > Details for python running bot_job_runner.py. Let it finish if it is working.",
      "When it is done, check its results before deciding anything. Do not start it again while it is running."]),
    (r"another chain run is in progress", "Another chain or dialer run was already running, so this one refused to start.",
     ["Nothing was started by this attempt. Let the other run finish, then start again if still needed."]),
    (r"stopped from the panel", "You pressed Stop in the panel. Nothing was closed; the workbook was left open.",
     ["Run the weekend chain again when ready. Finished steps are skipped."]),
    (r"excel is not running|workbook .* is not open|not open\)|is not open", "Excel was not running, or the Test PC2 workbook was not open in it (the cause of the 10/10-10/13 weekend refresh failures). Nothing was refreshed, exported or started.",
     ["On HUB-PC open Excel and the 'Test PC2 COl Cron and Dialer for BOT' workbook (from OneDrive on the Desktop) and let it finish loading.",
      "Leave it open and idle (no cell being edited, no dialog showing), then start the weekend chain again (run_weekend.bat)."]),
    (r"pre-flight failed", "Pre-flight found a problem before anything was refreshed, exported or started.",
     ["Open the chain log (path below) and search for 'pre-flight FAIL' - every problem is listed there with what to fix.",
      "Fix those, then start again."]),
    (r"interrupted|window was closed|asked to end", "The program was interrupted (Ctrl+C, the console window was closed, or the process was asked to end).",
     ["Check whether a refresh or a bot was in progress when it ended (see 'What finished' below). Excel may need a look.",
      "Then run again; finished steps are skipped."]),
    (r"privatecompany3 master account export|not pasting|download failed", "A source download (for example the PrivateCompany5 PrivateCompany3 export, which can sit in 'Queued') failed BEFORE anything was pasted, so the workbook was not changed.",
     ["If the report shows AUTOMATIC RESUME lines, the chain already waited and retried; read them for what it did.",
      "Check the source in a normal browser (PrivateCompany5 Report Monitor: is the PRIVATECOMPANY3 Master Account Export stuck on Queued?). Nothing needs undoing.",
      "Then run the weekend chain again; finished steps are skipped. PrivateCompany3BOB only needs one update a day - if today's is already in, the chain skips PrivateCompany3 by itself."]),
    (r"refresh", "A sheet refresh failed.",
     ["Open the refresh bot's log (PC2 Sheet Refresh Bot folder) and the chain log (path below).",
      "Make sure Excel is open with Test PC2 and READY, then run again."]),
    (r"email|smtp", "The alert email could not be sent.",
     ["The run itself is described here and in the log. Check the Bot_Report SMTP settings."]),
]


def diagnose(err: str) -> tuple[str, list[str]]:
    low = (err or "").lower()
    for rx, head, steps in CAUSES:
        if re.search(rx, low):
            return head, list(steps)
    return ("It stopped on a problem the program does not have a special explanation for - the reason line above is the exact message.",
            ["Read the reason line above and the last 40 lines of the chain log (path below).",
             "Fix what it says, then run again. Finished steps are skipped; a bot that already started is never restarted by itself."])


# ----------------------------------------------------------------------------- the file itself
STATUS_WORD = {"pass": "done", "fail": "FAILED", "running": "RUNNING (was running when this ended)", "dry": "practice (simulated)",
               "simulated": "practice (simulated)", "skipped": "skipped", "pending": "not reached", "test": "test"}


def _fmt_time(iso) -> str:
    try:
        return datetime.fromisoformat(str(iso)).strftime("%a %m/%d/%Y %I:%M %p")
    except Exception:  # noqa: BLE001
        return "-"


def bot_lines(data: dict, prof: dict, live: bool) -> list[str]:
    by = {s["id"]: s for s in data.get("steps") or []}
    out = []
    for step in prof.get("chain") or []:
        sid = step["id"]
        name = (prof.get("bots") or {}).get(step.get("bot"), {}).get("name") or step.get("label") or sid
        s, w = by.get(f"{sid}_start"), by.get(f"{sid}_wait")
        if w and w.get("incomplete"):
            txt = f"FINISHED but INCOMPLETE: {(w['incomplete'] or {}).get('text', '')}"
        elif w and w.get("status") == "pass":
            txt = f"STARTED and FINISHED. {w.get('detail', '')}".strip() if live else "practice only - simulated finish"
        elif w and w.get("status") == "fail":
            txt = f"STARTED but did NOT finish cleanly: {w.get('detail', '')}. It may still be running - check Task Manager before doing anything."
        elif w and w.get("status") == "running":
            txt = ("WAS RUNNING when this ended. It may STILL BE RUNNING (a bot is never killed by the chain) - look in Task Manager > "
                   "Details for python running bot_job_runner.py before doing anything.")
        elif s and s.get("status") in ("dry", "simulated"):
            txt = "practice: WOULD START only (nothing was started)"
        elif s and s.get("status") == "pass":
            txt = "STARTED (no finish recorded) - it may still be running."
        elif s and s.get("status") == "fail":
            txt = "failed to start: " + str(s.get("detail", ""))
        else:
            txt = "NOT started (the run ended before this step)"
        out.append(f"  {step.get('label', sid)}: {txt}")
    return out


def step_lines(data: dict) -> list[str]:
    by = {s["id"]: s for s in data.get("steps") or []}
    seen, out = set(), []
    for p in data.get("plan") or []:
        seen.add(p["id"])
        s = by.get(p["id"])
        if s:
            det = f" - {s['detail']}" if s.get("detail") else ""
            out.append(f"  [{STATUS_WORD.get(s.get('status'), s.get('status'))}] {s.get('label') or p['label']}{det}")
        else:
            out.append(f"  [not reached] {p['label']}")
    for s in data.get("steps") or []:
        if s["id"] not in seen:
            out.append(f"  [{STATUS_WORD.get(s.get('status'), s.get('status'))}] {s.get('label')}"
                       + (f" - {s['detail']}" if s.get("detail") else ""))
    return out or ["  (no steps recorded - it ended before the first step)"]


HEADLINES = {
    "PASSED": "PASSED - everything ran and finished.",
    "PASSED (PRACTICE)": "PASSED (PRACTICE) - real refreshes ran, bots were only simulated, nothing was started or sent.",
    "STOPPED": "STOPPED - you pressed Stop (or the run was stopped on purpose).",
    "FAILED": "FAILED - the chain hit a problem and hard-stopped. Nothing was retried.",
    "INCOMPLETE": "INCOMPLETE - a bot finished but did NOT attempt all its rows. This is not a pass. Nothing was retried or killed.",
    "CRASHED": "CRASHED - the program hit an unexpected error and stopped. Nothing was retried.",
    "INTERRUPTED": "INTERRUPTED - the program was told to end (Ctrl+C, window closed or process ended).",
    "ENDED UNEXPECTEDLY": "ENDED UNEXPECTEDLY - the program exited before it could write its own final summary.",
    "IN PROGRESS": "IN PROGRESS - the run is going now. If this line is still here and nothing is moving, see the 'if it died' notes below.",
    "DIED": "DIED - the run's process is gone but it never finished (crash, kill, reboot or power loss). Found by the watchdog.",
    "STALLED": "STALLED - the run's process is still alive but has recorded nothing for a long time. Found by the watchdog.",
}


def resume_lines(data: dict) -> list[str]:
    """The AUTOMATIC RESUME section (weekend.py -> chain.run_refresh_resilient records status.data['auto_resume'])."""
    ar = data.get("auto_resume") or {}
    ev = ar.get("events") or []
    if not ev and not ar.get("waiting"):
        return []
    out = [f"  Automatic resumes used: {ar.get('used', 0)} of {ar.get('max', '?')} (a refresh that failed before pasting anything is repeated "
           f"after a wait; nothing else is ever retried by the chain)"]
    w = ar.get("waiting")
    if w:
        out.append(f"  WAITING NOW to retry the refresh: until {str(w.get('until'))[11:16]} ({w.get('reason')})")
    out += [f"  {str(e.get('at'))[11:16]}  {e.get('text')}" for e in ev]
    return out


def build_what_happened(data: dict, prof: dict, *, outcome: str, err: str, live: bool, unattended: bool, written_by: str,
                        email_note: str, run_dir: Path | None = None, extra: list[str] | None = None,
                        now: datetime | None = None) -> str:
    now = now or datetime.now()
    run_id = data.get("run_id") or "?"
    log_path = data.get("log") or "(no log)"
    head, steps = diagnose(err) if outcome not in ("PASSED", "PASSED (PRACTICE)", "IN PROGRESS") else ("", [])
    used = int((data.get("auto_resume") or {}).get("used") or 0)
    headline = HEADLINES.get(outcome, outcome)
    if used:
        headline = headline.replace("Nothing was retried.", f"A refresh was automatically resumed {used} time(s) first (see below); nothing else was retried.")
    L = [f"WHAT HAPPENED - PC2 CRON CHAIN, WEEKEND PROFILE",
         f"Written {now:%a %m/%d/%Y %I:%M %p} CT by {written_by}. This file is rewritten on every exit, so it is always the latest word.",
         f"Machine: {os.environ.get('COMPUTERNAME', '')}   Mode: {'LIVE (bots really start)' if live else 'PRACTICE (bots are only simulated)'}   "
         f"Started by: {'the scheduler (unattended)' if unattended else 'a person / the panel'}",
         f"Run: {run_id}   Started: {_fmt_time(data.get('started'))}   Ended: {_fmt_time(data.get('finished')) if data.get('finished') else '-'}",
         "", f"RESULT: {headline}"]
    if err:
        L.append(f"Reason (exact message): {err}")
    if head:
        L += ["", "IN PLAIN ENGLISH", f"  {head}"]
    for e in extra or []:
        L.append(f"  {e}")
    rl = resume_lines(data)
    if rl:
        L += ["", "AUTOMATIC RESUME / PRIVATECOMPANY3 RULE"] + rl
    L += ["", "WHAT FINISHED AND WHAT DID NOT"] + step_lines(data)
    L += ["", "THE TWO BOTS"] + bot_lines(data, prof, live)
    L += ["", "SAFE TO KNOW",
          "  * Nothing was uploaded to PrivateCompany7 and no dialer ran (this profile has neither).",
          ("  * Nothing was retried automatically and nothing was killed. The workbook is left open." if not used else
           "  * The only automatic retry is a refresh that failed BEFORE pasting anything (listed above); no bot was restarted and nothing was killed. The workbook is left open."),
          "  * A bot that started but did not finish is never started again by the chain."]
    L += ["", f"EMAIL: {email_note}"]
    L += ["", "WHAT TO DO NEXT (Owner)"]
    if outcome == "PASSED":
        L.append("  1. Nothing. Optional: read exports\\<run>_weekend\\WEEKEND_REPORT.txt for the numbers.")
    elif outcome == "PASSED (PRACTICE)":
        L += ["  1. Nothing needs doing. To go live, the three real_start switches in config.json -> profiles.weekend must be flipped (Owner decides).",
              "  2. A practice run can be repeated: ask for the test lock to be reset with 'py -3 weekend.py --reset-test-lock --dry-run' (renames, deletes nothing)."]
    elif outcome == "IN PROGRESS":
        L.append("  1. Nothing yet. If this stays IN PROGRESS for hours with no new lines in the log, the process probably died - "
                 "the watchdog (if scheduled) emails you; otherwise follow 'If it died' below.")
    else:
        for n, s in enumerate(steps, 1):
            L.append(f"  {n}. {s}")
        L.append(f"  {len(steps) + 1}. Do NOT use --override-lock unless you have checked what a started bot already did.")
    L += ["", "IF GROK BOT (OR ANY OTHER ASSISTANT) IS NOT AVAILABLE - a person at HUB-PC can do all of this with Windows, Excel and this folder only",
          f"  1. Open the folder: {C.ROOT}",
          f"  2. Read this file, then the last 40 lines of the chain log: {log_path}",
          "     and exports\\<run>_weekend\\WEEKEND_REPORT.txt (what each step did and the row counts).",
          "  3. Open Task Manager > Details. Look for (a) python running bot_job_runner.py = a bot is STILL RUNNING: leave it, let it finish; "
          "(b) EXCEL.EXE marked 'Not responding'. Wait 10 minutes before touching either.",
          "  4. If nothing is running and the cause above is fixed, double-click run_weekend.bat (LIVE if the switches are on) - or run_weekend_practice.bat "
          "to rehearse. Finished steps are skipped; a bot that already started is never restarted by itself.",
          "  5. If you see 'DAILY LOCK' it already passed today: nothing to do. If you see 'pause.flag', delete state\\pause.flag.",
          "  6. Never run the bots by hand on a CSV a bot has already worked on today without checking its results first (it could double-work loans).",
          f"  7. Still stuck: send this file and the log to {SUPPORT_EMAIL}.",
          "", "FILES",
          f"  Chain log: {log_path}", f"  Run folder: {run_dir if run_dir else '(none)'}",
          f"  Status copy: {C.STATE_DIR / ('chain_status_' + str(run_id) + '.json')}"]
    return "\n".join(L) + "\n"


# ----------------------------------------------------------------------------- self-cleanup
def peek_running_file() -> tuple[dict, bool]:
    """(info from state\\chain.running, owner pid still alive). ({}, False) when there is no file."""
    try:
        info = json.loads(C.RUNNING_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, False
    except Exception:  # noqa: BLE001
        return {"unreadable": True}, False
    try:
        pid = int(info.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return info, bool(pid and pid != os.getpid() and C.pid_alive(pid))


def remove_stale_control_flags(log: "C.ChainLog", before_ts: float) -> list[str]:
    """stop.flag / skip.flag that already existed before THIS process started are leftovers (a flag pressed during this run is
    newer and is kept). Only call this while holding chain.running (so no other chain process is alive). pause.flag is never
    removed here - a stale pause is reported, not silently cleared."""
    removed = []
    for f in (C.STOP_FLAG, C.SKIP_FLAG):
        try:
            if f.exists() and f.stat().st_mtime < before_ts - 1:
                f.unlink()
                removed.append(f.name)
                log.warn(f"cleanup: stale {f.name} from before this run started - removed")
        except OSError:
            pass
    return removed


def reset_test_locks(log: "C.ChainLog", kind: str, live_pid_alive: bool = False) -> list[str]:
    """PRACTICE locks only: rename (never delete) today's daily lock + progress file of a *_dry kind so a rehearsal can be repeated.
    Live kinds ('weekend') are refused here - a live lock is never auto-reset."""
    if not kind.endswith("_dry"):
        raise ValueError(f"refusing to reset a live lock kind ({kind}) - live locks are never auto-reset")
    if live_pid_alive:
        log.warn("cleanup: not resetting test locks - a chain process is alive")
        return []
    stamp = datetime.now().strftime("%H%M%S")
    renamed = []
    day = f"{datetime.now():%Y-%m-%d}"
    for pat in (f"daily_lock_{day}_{kind}.json", f"progress_{day}_{kind}.json"):
        p = C.STATE_DIR / pat
        if p.exists():
            new = p.with_name(p.name + f".reset_{stamp}")
            try:
                os.replace(p, new)
                renamed.append(f"{p.name} -> {new.name}")
                log.warn(f"cleanup: test lock reset by renaming {p.name} -> {new.name}")
            except OSError as exc:
                log.warn(f"cleanup: could not rename {p.name}: {exc}")
    return renamed