#!/usr/bin/env python3
"""
OVERNIGHT REPORT - one email every morning: what ran overnight on HUB-PC, what failed, and whether the H: drive or the PC
had trouble (2026-10-26, Claude; Owner approved: "a morning report of what ran, what failed and any disk errors" by email,
extending the chain's own channel).  Stdlib only.  pythonw-friendly (no window).

Why: on Sun 10/25 the H: USB drive stalled from 09:05 Sat; the vault, Notes Scraper, health check, Cron Chain and S.D.I.R all
failed one after another, the PC was hard-reset at 10:47 and nothing ran Sunday night - and no single place said so.

It READS ONLY (window: 6 PM yesterday -> now):
  * Card Vault       C:\\CCVault\\logs\\nights.jsonl
  * Notes Scraper    C:\\NotesScraper\\logs\\nights.jsonl
  * PC2 Cron Chain    state\\chain_status_*.json (this folder)
  * S.D.I.R          Desktop\\S.D.I.R\\logs\\SDIR_<today>_*.log
  * Task Scheduler   schtasks.exe /query (NOT PowerShell - PowerShell hangs while H: hangs)
  * H: drive         C:\\GrokHealth\\state\\status.json + alerts.jsonl (H Drive Guard, Grok Bot) - never touches H: itself
  * Windows          System log via wevtutil.exe: disk/Ntfs warnings, unexpected restarts (Kernel-Power 41 / 6008)
  * Restore point    C:\\NightlyGuards\\logs\\restore_point.log
Then it writes state\\overnight_report_<date>.json and sends ONE email to Owner through weekend.notify (Bot_Report SMTP, the
same channel and recipient guard the chain and the 4:45 health check use). It never starts, stops or restarts anything.

  pyw -3 overnight_report.py             # what the 8:30 AM task 'PC2 Overnight Report' runs
  py  -3 overnight_report.py --dry-run   # print the report, write ..._dryrun.json, send nothing
Exit code: 0 = all OK, 1 = something needs a look, 2 = the report itself failed.
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import procsafe as PS  # noqa: E402

VERSION = "1.0.0"
DESKTOP = ROOT.parent
VAULT_JOURNAL = Path(r"C:\CCVault\logs\nights.jsonl")
NOTES_JOURNAL = Path(r"C:\NotesScraper\logs\nights.jsonl")
SDIR_LOGS = DESKTOP / "S.D.I.R" / "logs"
GROK = Path(os.environ.get("GROKHEALTH_HOME") or r"C:\GrokHealth") / "state"
RESTORE_LOG = Path(r"C:\NightlyGuards\logs\restore_point.log")
TASKS = ["Contract Card Vault Nightly", "Notes Scraper Nightly", "PC2 Morning Health Check", "PC2 Cron Chain",
         "Daily System Restore Point", "S.D.I.R", "H Drive Guard"]
NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"
OK, LOOK, NONE = "OK", "LOOK", "DID NOT RUN"


def window_start(now: datetime) -> datetime:
    return (now - timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return []


def _ts(s: str) -> datetime | None:
    s = str(s or "").strip().replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


# ----------------------------------------------------------------------------- bots that keep a nights.jsonl journal
def journal_section(name: str, path: Path, since: datetime) -> dict:
    events = []
    for line in _read_lines(path):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        t = _ts(e.get("t"))
        if t and t >= since:
            events.append(e)
    if not events:
        return {"name": name, "status": NONE, "detail": "no run recorded since 6 PM yesterday"}
    late = [e for e in events if e.get("event") == "outside_window"]
    real = [e for e in events if e.get("event") in ("finished", "aborted", "skipped")]
    last = real[-1] if real else events[-1]   # lead with the last real outcome; a refused late start is a footnote
    ev = last.get("event", "?")
    when = str(last.get("t", ""))[11:16]
    if ev == "finished":
        errs = int(last.get("errors") or 0)
        detail = f"{last.get('outcome', 'finished')} at {when}: {last.get('done', '?')}/{last.get('total', '?')} done, {errs} errors"
        status = OK if errs == 0 else LOOK
    elif ev == "outside_window" and len(events) == len(late):
        detail = f"did not run in its window; a late start at {late[-1].get('fired_at', when)} was correctly refused (PC was off/restarting?)"
        status = LOOK
    else:
        detail = f"{ev.upper()} at {when}: {last.get('check', '')} {last.get('reason', '')}".strip()
        status = LOOK
    if late and ev != "outside_window":
        detail += f" (also a late start at {late[-1].get('fired_at')} that was refused)"
    return {"name": name, "status": status, "detail": detail[:400]}


# ----------------------------------------------------------------------------- PC2 Cron Chain
def chain_section(since: datetime) -> dict:
    best = None
    for p in sorted(glob.glob(str(ROOT / "state" / "chain_status_2*.json"))):
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        st = _ts(d.get("started"))
        if st and st >= since:
            best = d
    if not best:
        return {"name": "PC2 Cron Chain", "status": NONE, "detail": "no chain run started since 6 PM yesterday"}
    res = str(best.get("result") or "?").upper()
    when = f"{str(best.get('started', ''))[11:16]}-{str(best.get('finished') or '')[11:16] or 'still running'}"
    detail = f"{res} ({when})"
    if best.get("error"):
        detail += f": {best.get('error')}"
    return {"name": "PC2 Cron Chain", "status": OK if res == "PASS" else LOOK, "detail": detail[:400]}


def _latest_chain(since: datetime) -> dict | None:
    best = None
    for p in sorted(glob.glob(str(ROOT / "state" / "chain_status_2*.json"))):
        try:
            d = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not re.fullmatch(r"\d{8}_\d{6}", str(d.get("run_id") or "")):
            continue        # only real chain runs (a hand-made side status file must never stand in for the morning run)
        st = _ts(d.get("started"))
        if st and st >= since:
            best = d
    return best


def end_steps_section(since: datetime) -> dict:
    """2026-10-27: the chain can PASS while an end step fails or E2 leaves a loan unposted (<QUOTE_ID>) - list them."""
    d = _latest_chain(since)
    name = "Chain end steps (E2 Mail-In)"
    if not d or not d.get("e2"):
        return {"name": name, "status": OK, "detail": "no end step ran"}
    bad, parts = False, []
    e2 = d.get("e2") or {}
    if e2.get("enabled", True) and e2:
        miss = dict(e2.get("bot_statuses") or {})
        try:      # a loan a person has since posted by hand (mailin_needs_person.py --mark) no longer needs a person
            import privatecompany2_mailin as PC2M
            lp = ROOT / "state" / "privatecompany2_mailin_ledger.csv"
            if not lp.is_file():
                raise FileNotFoundError(lp)
            open_ids = {x["loan_id"] for x in PC2M.needs_person(PC2M.read_ledger(lp), str(d.get("date") or ""))}
            hand = [k for k in miss if PC2M.norm_id(k) not in open_ids]
            miss = {k: v for k, v in miss.items() if k not in hand}
        except Exception:  # noqa: BLE001 - the report never fails over this
            hand = []
        res = str(e2.get("result") or "?")
        parts.append(f"E2 {res}: posted {e2.get('posted', 0)} (${float(e2.get('posted_total') or 0):,.2f})"
                     + (f"; NOT posted - needs a person: {', '.join(f'{k} ({v})' for k, v in miss.items())}" if miss else "")
                     + (f"; posted by hand since: {', '.join(hand)}" if hand else ""))
        bad = bad or bool(miss) or not res.startswith(("PASS", "SKIPPED", "PRACTICE"))
    return {"name": name, "status": LOOK if bad else OK, "detail": " | ".join(parts)[:500]}


# ----------------------------------------------------------------------------- S.D.I.R
def sdir_section(now: datetime) -> dict:
    logs = [p for p in sorted(glob.glob(str(SDIR_LOGS / f"SDIR_{now:%Y-%m-%d}_*.log"))) if "TEST" not in p]
    if not logs:
        return {"name": "S.D.I.R", "status": NONE, "detail": "no S.D.I.R run today yet"}
    runs, sent = [], 0
    for p in logs:
        lines = _read_lines(Path(p))
        fail = [l for l in lines if "FAILED at" in l]
        mail = [l for l in lines if "Findings email] PASS" in l]
        sent += len(mail)
        start = os.path.basename(p)[16:22]
        label = f"{start[:2]}:{start[2:4]}"
        if mail:
            runs.append((OK, f"{label} findings email sent"))
        elif fail:
            runs.append((LOOK, f"{label} FAILED: {fail[-1].split('FAILED at', 1)[1].strip()[:200]}"))
        else:
            runs.append((LOOK, f"{label} did not finish (last: {(lines[-1] if lines else '(empty)')[20:140].strip()})"))
    status = OK if runs[-1][0] == OK or any(r[0] == OK for r in runs) else LOOK
    detail = "; ".join(r[1] for r in runs)
    if sent > 1:
        status, detail = LOOK, detail + f" - NOTE: findings email sent {sent} times today"
    return {"name": "S.D.I.R", "status": status, "detail": detail[:500]}


# ----------------------------------------------------------------------------- Task Scheduler (schtasks, not PowerShell)
RESULT_MEANING = {0x800710E0: "did not start (PC was off or no one was signed in)", 0xC000013A: "closed / stopped by hand",
                  0x41306: "ended by its time limit (stuck)", 0x8004131F: "an instance was already running",
                  0x1: "the job reported a failure", 0x2: "the job reported a failure (2)", 0x4: "the job reported code 4",
                  0x41303: "has not run yet"}


def result_text(raw: str) -> str:
    try:
        code = int(str(raw).strip()) & 0xFFFFFFFF
    except ValueError:
        return str(raw)
    return f"0x{code:X} - {RESULT_MEANING.get(code, 'see Task Scheduler')}"


def tasks_section(runner=None) -> dict:
    run = runner or PS.run
    rows = []
    try:
        cp = run(["schtasks.exe", "/query", "/fo", "CSV", "/v"], 60, encoding="mbcs", errors="replace")
        text = cp.stdout or ""
    except subprocess.TimeoutExpired:
        return {"name": "Scheduled tasks", "status": LOOK, "detail": "schtasks did not answer in 60 s", "rows": []}
    except Exception as e:  # noqa: BLE001
        return {"name": "Scheduled tasks", "status": LOOK, "detail": f"schtasks error {type(e).__name__}", "rows": []}
    seen = {}
    for r in csv.DictReader(io.StringIO(text)):
        tn = (r.get("TaskName") or "").strip("\\")
        if tn in TASKS and tn not in seen:
            seen[tn] = {"task": tn, "last_run": r.get("Last Run Time", ""), "result": r.get("Last Result", ""),
                        "next": r.get("Next Run Time", ""), "state": r.get("Scheduled Task State", "")}
    bad = []
    for tn in TASKS:
        r = seen.get(tn)
        if not r:
            bad.append(f"{tn}: not found")
            continue
        rows.append(r)
        if r["state"].lower() == "disabled":
            bad.append(f"{tn}: DISABLED")
        elif str(r["result"]).strip() not in ("0", "267009", "267011"):   # 0 ok, 0x41301 running, 0x41303 not yet run
            bad.append(f"{tn}: last result {result_text(r['result'])} ({r['last_run']})")
    return {"name": "Scheduled tasks", "status": LOOK if bad else OK,
            "detail": ("; ".join(bad) if bad else f"all {len(rows)} tasks enabled, last results OK")[:500], "rows": rows}


# ----------------------------------------------------------------------------- H: drive (H Drive Guard) + Windows events
def h_section(since: datetime) -> dict:
    try:
        st = json.loads((GROK / "status.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        st = {}
    age = time.time() - float(st.get("heartbeat_epoch") or 0)
    alerts = []
    for line in _read_lines(GROK / "alerts.jsonl"):
        try:
            a = json.loads(line)
        except ValueError:
            continue
        t = _ts(a.get("time"))
        if t and t >= since and (a.get("to") or a.get("action")) not in ("ok", "OK", None):
            alerts.append(f"{str(a.get('time'))[11:16]} {a.get('to') or a.get('action')}: {str(a.get('message') or a.get('reason') or '')[:90]}")
    if not st:
        return {"name": "H: drive", "status": LOOK, "detail": "H Drive Guard status not found (is the 'H Drive Guard' task running?)"}
    now_state = f"now {st.get('overall', '?').upper()} (H: {st.get('h_state')}, checked {int(age // 60)} min ago)"
    if age > 1800:
        now_state += " - STALE: the guard has not run for 30+ min"
    status = OK if st.get("overall") == "ok" and age <= 1800 and not alerts else LOOK
    detail = now_state + (f"; overnight alerts: {' | '.join(alerts[:5])}" if alerts else "; no H: alerts overnight")
    return {"name": "H: drive", "status": status, "detail": detail[:500]}


def wevtutil_events(since: datetime, runner=None) -> list[dict]:
    ms = max(60_000, int((datetime.now() - since).total_seconds() * 1000))
    q = (f"*[System[(Level=1 or Level=2 or Level=3 or EventID=41 or EventID=6008) and "
         f"TimeCreated[timediff(@SystemTime) <= {ms}]]]")
    exe = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wevtutil.exe")
    run = runner or PS.run
    cp = run([exe, "qe", "System", f"/q:{q}", "/f:xml", "/c:2000"], 60, encoding="utf-8", errors="replace")
    out = []
    try:
        root = ET.fromstring("<E>" + (cp.stdout or "") + "</E>")
    except ET.ParseError:
        return out
    for ev in root.iter(NS + "Event"):
        s = ev.find(NS + "System")
        prov = s.find(NS + "Provider").get("Name") if s is not None and s.find(NS + "Provider") is not None else ""
        try:
            eid = int(s.find(NS + "EventID").text)
        except (AttributeError, ValueError, TypeError):
            continue
        tc = s.find(NS + "TimeCreated")
        out.append({"provider": prov, "id": eid, "time": tc.get("SystemTime") if tc is not None else ""})
    return out


def windows_section(since: datetime, runner=None) -> dict:
    try:
        evs = wevtutil_events(since, runner)
    except subprocess.TimeoutExpired:
        return {"name": "Windows", "status": LOOK, "detail": "System log query did not answer in 60 s"}
    except Exception as e:  # noqa: BLE001
        return {"name": "Windows", "status": LOOK, "detail": f"System log query error {type(e).__name__}"}
    disk = [e for e in evs if e["provider"].lower() == "disk" and e["id"] in (153, 129, 157, 51, 11)]
    ntfs = [e for e in evs if e["provider"].lower() in ("ntfs", "microsoft-windows-ntfs") and e["id"] in (50, 140, 98)]
    resets = [e for e in evs if (e["provider"] == "Microsoft-Windows-Kernel-Power" and e["id"] == 41) or e["id"] == 6008]
    parts = [f"{len(disk)} disk warnings", f"{len(ntfs)} file-system warnings", f"{len(resets)} unexpected restart events"]
    if resets:
        local = set()
        for e in resets:
            try:   # SystemTime is UTC ('2026-10-26T16:47:13.5Z') -> this PC's local time (CT)
                utc = datetime.strptime(e["time"][:19], "%Y-%m-%dT%H:%M:%S")
                local.add((utc + (datetime.now() - datetime.utcnow())).strftime("%m/%d %I:%M %p"))
            except ValueError:
                continue
        parts[-1] += f" (at {', '.join(sorted(local)[:3])} CT)"
    bad = disk or ntfs or resets
    return {"name": "Windows", "status": LOOK if bad else OK, "detail": ", ".join(parts)}


def restore_section(since: datetime) -> dict:
    lines = [l for l in _read_lines(RESTORE_LOG) if (_ts(l[:19]) or datetime.min) >= since]
    if not lines:
        return {"name": "Restore point", "status": NONE, "detail": "no restore-point run since 6 PM yesterday"}
    last = lines[-1][21:]
    return {"name": "Restore point", "status": OK if last.startswith("done") and "exit 0" in last else LOOK, "detail": last[:300]}


# ----------------------------------------------------------------------------- report + email
def build(now: datetime, sections=None) -> dict:
    since = window_start(now)
    secs = sections if sections is not None else [
        journal_section("Card Vault (8:30 PM)", VAULT_JOURNAL, since),
        journal_section("Notes Scraper (3:05 AM)", NOTES_JOURNAL, since),
        chain_section(since),
        end_steps_section(since),
        sdir_section(now),
        restore_section(since),
        h_section(since),
        windows_section(since),
        tasks_section(),
    ]
    look = [s for s in secs if s["status"] != OK]
    return {"result": "OK" if not look else "NEEDS A LOOK", "date": f"{now:%Y-%m-%d}", "when": f"{now:%a %m/%d %I:%M %p}",
            "since": f"{since:%a %m/%d %I:%M %p}", "pc": os.environ.get("COMPUTERNAME") or socket.gethostname(),
            "version": VERSION, "sections": secs, "look_count": len(look)}


def text(rep: dict) -> str:
    lines = [f"OVERNIGHT REPORT - {rep['result']} - {rep['pc']} - {rep['when']} CT",
             f"Covers {rep['since']} -> now.", ""]
    for s in rep["sections"]:
        lines.append(f"  [{s['status']:<11}] {s['name']}: {s['detail']}")
    lines += ["", "This report only reads logs. It never starts, stops or restarts anything.",
              "If H: shows trouble: re-seat the vault drive; if the PC restarted overnight, sign in (AnyDesk works at the sign-in screen)."]
    return "\n".join(lines)


def send(rep: dict, log) -> bool:
    import chain as C
    import weekend as W
    full = C.load_config()
    prof = C.main_profile(full)
    ecfg = C.main_effective_cfg(full, prof)
    subj, body = C._snapshot(f"OVERNIGHT REPORT {rep['result']} - {rep['when']}", text(rep), lambda SE: SE.overnight(rep))
    return bool(W.notify(ecfg, prof, log, True, subj, body))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Overnight report (read-only + one email to Owner)")
    ap.add_argument("--dry-run", action="store_true", help="print and write the _dryrun file; send nothing")
    a = ap.parse_args(argv)
    import chain as C
    now = datetime.now()
    log = C.ChainLog(ROOT / "logs" / f"overnight_report_{now:%Y%m%d}.log")
    try:
        rep = build(now)
    except Exception as e:  # noqa: BLE001
        log.fail(f"OVERNIGHT REPORT could not be built: {type(e).__name__}: {e}")
        return 2
    out = ROOT / "state" / f"overnight_report_{rep['date']}{'_dryrun' if a.dry_run else ''}.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        os.replace(tmp, out)
    except OSError:
        pass
    if a.dry_run:
        print(text(rep))
        log.dry(f"OVERNIGHT REPORT {rep['result']} (dry run, nothing sent)")
    else:
        try:
            rep["emailed"] = send(rep, log)
        except Exception as e:  # noqa: BLE001
            log.warn(f"overnight report email could not be sent: {type(e).__name__}: {str(e)[:160]}")
    log.info(f"OVERNIGHT REPORT {rep['result']} - {rep['look_count']} item(s) need a look - {out}")
    return 0 if rep["result"] == "OK" else 1


if __name__ == "__main__":
    sys.exit(main())
