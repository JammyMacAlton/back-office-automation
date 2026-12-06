#!/usr/bin/env python3
"""
PC2 Cron Chain - WATCHDOG (2026-10-15, Owner; switched to the MAIN chain 2026-10-19).  Stdlib only; no dependency on Grok Bot.

2026-10-19 (Owner: "i guess just switch it"): it now watches the MAIN chain (chain.py - 'PC2 Cron Chain', all three crons) - task
'PC2 Cron Chain Watchdog', daily from 5:00 AM local every 10 min for 14 h (2026-10-22; was 7:30 AM). It still also recognises a weekend.py run (profile 'weekend') while that task
exists. QUIET RULES: only a run that is RUNNING right now is looked at; a MAIN chain practice run is never reported
(main_chain.watchdog.report_practice_runs=false), so while the main chain is switched off (real_start false / task disabled) the watchdog
finds nothing, writes nothing and sends nothing. It never starts a bot, never re-runs a cron, never restarts / kills / resumes anything.

Run it every ~10 minutes on Sat + Sun (a Windows task for it is NOT installed; see scripts\\install_weekend_watchdog.ps1.txt).
It covers the one thing a run cannot report on its own: a run that DIED silently (killed, hard crash, reboot, power loss) or
STALLED (alive but recording nothing).  When it finds one it
  1. writes WHAT_HAPPENED.txt (plain English, next steps for Owner and for a person without any assistant),
  2. emails owner@example.com ONLY (and texts the Command Center notify list once per incident - sms_notify.py), through the existing Bot_Report SMTP channel (weekend.notify - same guard, same channel),
  3. remembers it (state\\weekend_watchdog_state.json) so the same problem is mailed once, not every 10 minutes.
Also (2026-10-17): INTERFERENCE - while a chain bot is working, another Command Center bot / chromedriver (not the chain's) is running.
When such a bot finishes or stops, Command Center's global Chrome cleanup can close the chain bot's browsers (Sat 10/17 10:28: Clark Kent
finished and Auth Cron lost all 12 Chrome sessions). It texts the Command Center list + emails Owner ONCE per incident (the incident is the set of
foreign process ids); it never touches those processes and does not rewrite WHAT_HAPPENED.txt (the run itself is fine).
It NEVER restarts, kills, resumes or edits a run, never touches Excel / Chrome / the bots, never deletes anything.
Only LIVE runs are emailed (a practice run logs WOULD EMAIL, like the chain itself).
Exit code: 0 = nothing wrong, 1 = a problem was found (so Task Scheduler shows it).

  py -3 weekend_watchdog.py                 # normal
  py -3 weekend_watchdog.py --dry-run       # report what it WOULD do; writes/sends nothing
  py -3 weekend_watchdog.py --stall-minutes 60
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

import chain as C
import procwatch as PW
import sms_notify as SMS
import weekend as W
import weekend_safeguards as S

DEFAULTS = {"stall_minutes": 45, "status_only_grace_minutes": 10, "check_missed_start": False,
            "scheduled_start_hhmm": "05:05", "missed_start_grace_minutes": 60, "max_run_age_hours": 36}


def _read(path: Path) -> dict:
    try:
        v = json.loads(Path(path).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def state_path() -> Path:
    return C.STATE_DIR / "weekend_watchdog_state.json"


WATCHED_PROFILES = ("main", "weekend")


def weekend_status_records(now: float, max_age_h: float, report_main_practice: bool = False) -> list[dict]:
    """Per-run status copies (state\\chain_status_<run>.json) of MAIN chain (chain.py) and WEEKEND runs that say RUNNING and started
    recently. A main-chain PRACTICE run is left out unless report_main_practice (quiet while the main chain is not live)."""
    out = []
    for p in sorted(C.STATE_DIR.glob("chain_status_*.json")):
        d = _read(p)
        if d.get("profile") not in WATCHED_PROFILES or d.get("result") != "RUNNING":
            continue
        if d.get("profile") == "main" and (d.get("flags") or {}).get("dry_run", True) and not report_main_practice:
            continue
        try:
            started = datetime.fromisoformat(str(d.get("started"))).timestamp()
        except Exception:  # noqa: BLE001
            continue
        if now - started > max_age_h * 3600:
            continue
        d["_started_ts"] = started
        out.append(d)
    return out


def last_activity(data: dict) -> tuple[float, str]:
    """Newest sign of life: the chain log, the status copy, anything directly in the run's export folder (bot progress / runner log)."""
    rid = data.get("run_id")
    main = data.get("profile") == "main"
    cands = [Path(str(data.get("log") or C.LOG_DIR / (f"chain_{rid}.log" if main else f"weekend_{rid}.log"))), C.STATE_DIR / f"chain_status_{rid}.json"]
    rd = run_dir_of(data)
    if rd.is_dir():
        try:
            cands += [x for x in rd.iterdir() if x.is_file()]
        except OSError:
            pass
    best, what = 0.0, "nothing found"
    for c in cands:
        try:
            m = c.stat().st_mtime
        except OSError:
            continue
        if m > best:
            best, what = m, c.name
    return best, what


def run_dir_of(data: dict) -> Path:
    rid = data.get("run_id")
    return C.EXPORT_DIR / (str(rid) if data.get("profile") == "main" else f"{rid}_weekend")


def planned_wait(d: dict, now: float, grace_min: float = 10.0) -> str | None:
    """The run says it is deliberately waiting (auto-resume, or the Auth Cron 09:00 / SDIR hold).
    Returns a text while that wait is still inside its planned time (+ grace), else None.
    A DEAD process is still reported - only 'stalled' is excused."""
    candidates = []
    w = (d.get("auto_resume") or {}).get("waiting")
    if isinstance(w, dict):
        candidates.append((w, "planned wait before an automatic resume"))
    w2 = d.get("not_before_wait")
    if isinstance(w2, dict):
        candidates.append((w2, "planned wait until Auth Cron may start"))
    for w, label in candidates:
        try:
            until = datetime.fromisoformat(str(w.get("until"))).timestamp()
        except Exception:  # noqa: BLE001
            continue
        if now <= until + grace_min * 60:
            return f"{label} until {datetime.fromtimestamp(until):%I:%M %p} ({w.get('reason')})"
    return None


def interference(d: dict, pid: int, live: bool, hub_dist: str, snap=None) -> dict | None:
    """A LIVE run whose bot is working right now, while a process that is not the chain's (another Command Center bot / chromedriver) runs.
    Read-only. None when no chain bot is running or nothing foreign is there. The incident key holds the foreign pids, so a NEW foreign
    process is a new incident and the same one is reported once."""
    if not live:
        return None
    # 2026-11-23: auth_cron_sdir_wait is the planned hold after 09:00, not a chain bot working.
    # SDIR / Clark Kent running during that hold is expected and must not raise INTERFERENCE.
    waits = [s for s in d.get("steps") or []
             if str(s.get("id", "")).endswith("_wait") and not str(s.get("id", "")).endswith("_sdir_wait")
             and s.get("status") == "running"]
    if not waits:
        return None
    found = PW.foreign_now([pid], hub_dist, snap)
    if not found:
        return None
    rid = d.get("run_id")
    bots = ", ".join(str(w.get("label") or w.get("id")).replace("Wait for ", "").replace(" to finish", "") for w in waits)
    return {"kind": "INTERFERENCE", "run_id": rid, "data": d, "live": live, "bots": bots, "found": PW.describe(found),
            "key": f"{rid}:INTERFERENCE:" + "-".join(str(x["pid"]) for x in found),
            "reason": (f"another Command Center bot / chromedriver is running while {bots} works: {PW.describe(found)}. When it finishes or "
                       f"stops, Command Center's global Chrome cleanup can close the chain bot's browsers"),
            "evidence": [f"{x['what']} (pid {x['pid']})" for x in found[:8]] + ["alert only - the watchdog never touches these processes"]}


def evaluate(now: float, wd: dict, prof: dict, pid_alive=None, hub_dist: str | None = None, snap=None, main_wd: dict | None = None) -> list[dict]:
    """Findings: [{kind, run_id, data, live, reason, evidence[]}]. Read-only. pid_alive / snap (the process listing) are injectable for tests.
    hub_dist is the Command Center folder: given, a working chain bot + a foreign bot process is an INTERFERENCE finding."""
    pid_alive = pid_alive or C.pid_alive
    cfg = {**DEFAULTS, **(wd or {})}
    info, _ = S.peek_running_file()
    mcfg = {**DEFAULTS, **(main_wd if main_wd is not None else (wd or {}))}   # main_chain.watchdog for MAIN chain runs
    recs = weekend_status_records(now, max(float(cfg["max_run_age_hours"]), float(mcfg["max_run_age_hours"])),
                                  bool(mcfg.get("report_practice_runs", False)))
    findings = []
    wcfg = cfg
    for d in recs:
        cfg = mcfg if d.get("profile") == "main" else wcfg
        if (now - d["_started_ts"]) / 3600 > float(cfg["max_run_age_hours"]):
            continue
        rid = d.get("run_id")
        live = not (d.get("flags") or {}).get("dry_run", False)
        if any(o is not d and o["_started_ts"] > d["_started_ts"] for o in recs):
            continue   # a newer weekend run exists: this record is a leftover that a later run already superseded
        act, act_name = last_activity(d)
        idle_min = (now - act) / 60 if act else 1e9
        pid = int(info.get("pid") or 0) if info.get("run_id") == rid else 0
        if pid:
            if not pid_alive(pid):
                findings.append({"kind": "DIED", "run_id": rid, "data": d, "live": live,
                                 "reason": (f"no longer running: the chain process (pid {pid}) is gone but run {rid} never finished - "
                                            f"it was killed, crashed hard, or the PC rebooted / lost power"),
                                 "evidence": [f"state\\chain.running names pid {pid}, which is not alive",
                                              f"last sign of life {idle_min:,.0f} min ago ({act_name})"]})
            elif idle_min > float(cfg["stall_minutes"]) and not planned_wait(d, now):
                findings.append({"kind": "STALLED", "run_id": rid, "data": d, "live": live,
                                 "reason": (f"stalled: process {pid} is alive but nothing has been recorded for {idle_min:,.0f} min "
                                            f"(limit {cfg['stall_minutes']} min)"),
                                 "evidence": [f"newest activity: {act_name} at {datetime.fromtimestamp(act):%a %m/%d %I:%M %p}",
                                              f"the status says it is on: {d.get('now')}"]})
            elif hub_dist:
                f = interference(d, pid, live, hub_dist, snap)
                if f:
                    findings.append(f)
        elif info.get("run_id") and info.get("run_id") != rid and pid_alive(int(info.get("pid") or 0)):
            continue   # a different run owns the lock right now
        elif idle_min > float(cfg["status_only_grace_minutes"]):
            findings.append({"kind": "DIED", "run_id": rid, "data": d, "live": live,
                             "reason": (f"no longer running: run {rid} still says RUNNING but there is no chain.running lock and no process, "
                                        f"and nothing was recorded for {idle_min:,.0f} min"),
                             "evidence": [f"last sign of life {idle_min:,.0f} min ago ({act_name})"]})
    cfg = wcfg
    for f in findings:
        f.setdefault("profile", (f.get("data") or {}).get("profile") or "weekend")
    if cfg.get("check_missed_start"):
        f = missed_start(now, cfg, prof)
        if f:
            findings.append(f)
    if mcfg.get("check_missed_start"):   # 2026-10-23 review fix #10: the MAIN chain (5:05 AM, 7 days) never started today
        f = main_missed_start(now, mcfg)
        if f:
            findings.append(f)
    return findings


# 2026-10-23 harden (Owner: the missed-start email must not go silent just because the 4:45 check alerted about something else).
# The 4:45 check can only report "the chain cannot start" one way: Windows could not start a new program (the 5:05 task is cmd.exe
# -> py). Only that FAIL counts as the same problem. H: drive, PowerShell, memory or console-process alerts are different problems.
CHAIN_START_CHECKS = frozenset({"new program start (cmd)"})


def health_alert_same_problem(day: str) -> dict | None:
    """{'sent_at', 'what'} when the 4:45 AM health check already ALERTED today about a problem that stops the chain from starting
    (a FAIL in CHAIN_START_CHECKS, or a check marked chain_start=true). None otherwise - including when it alerted about something
    unrelated. Read-only. Never raises."""
    try:
        import morning_health_check as MH
        d = json.loads(MH.status_paths(day, False)[0].read_text(encoding="utf-8"))
        a = d.get("alert") or {}
        if not (a.get("sent") and a.get("sent_at")):
            return None
        same = [c.get("name") for c in d.get("checks") or [] if c.get("status") == "FAIL"
                and (c.get("name") in CHAIN_START_CHECKS or c.get("chain_start") is True)]
        return {"sent_at": a["sent_at"], "what": ", ".join(str(x) for x in same)} if same else None
    except Exception:  # noqa: BLE001
        return None


def health_alert_sent(day: str) -> str | None:
    """sent_at when the 4:45 AM health check (morning_health_check.py, Grok 10/23) already alerted Owner today, else None."""
    try:
        import morning_health_check as MH
        return MH.already_alerted(day)
    except Exception:  # noqa: BLE001
        return None


def main_missed_start(now: float, mcfg: dict, full_cfg: dict | None = None) -> dict | None:
    """The LIVE main chain was due by scheduled_start_hhmm + missed_start_grace_minutes and nothing started today: no chain log and
    no daily lock for today (a run that started and then failed has its own alert). If the 4:45 AM health check already alerted
    this morning, the finding is logged but not mailed/texted again (one alert per problem - Grok's dedupe flag)."""
    full = full_cfg if full_cfg is not None else _full_cfg()
    dt = datetime.fromtimestamp(now)
    if not full.get("real_start"):
        return None
    days = (full.get("main_chain") or {}).get("days") or C.MAIN_DAYS
    if W.WEEKDAY_NAMES[dt.weekday()] not in days:
        return None
    hh, mm = (int(x) for x in str(mcfg["scheduled_start_hhmm"]).split(":"))
    due = dt.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp() + float(mcfg["missed_start_grace_minutes"]) * 60
    if now < due:
        return None
    if list(C.LOG_DIR.glob(f"chain_{dt:%Y%m%d}_*.log")) or (C.STATE_DIR / f"daily_lock_{dt:%Y-%m-%d}_chain.json").exists():
        return None
    rid = f"missed_main_{dt:%Y%m%d}"
    f = {"kind": "NEVER STARTED", "run_id": rid, "live": True, "profile": "main",
         "data": {"run_id": rid, "steps": [], "plan": [], "flags": {"dry_run": False, "unattended": True}, "started": None,
                  "profile": "main", "log": "(no log - the run never started)"},
         "reason": (f"the PC2 Cron Chain did not start today: nothing began by {mcfg['scheduled_start_hhmm']} + "
                    f"{mcfg['missed_start_grace_minutes']} min (no chain log or daily lock for today)"),
         "evidence": ["the 'PC2 Cron Chain' task may be disabled, the PC may have been off/asleep/rebooting, or Windows could not start it",
                      "the watchdog only reports - start it with run_chain.bat or the panel if today's run is still wanted"]}
    same = health_alert_same_problem(f"{dt:%Y-%m-%d}")
    if same:
        f["no_alert_reason"] = (f"the 4:45 AM health check already alerted at {same['sent_at']} about the same problem "
                                f"({same['what']} failed = the chain could not start) - one alert per problem")
    else:
        other = health_alert_sent(f"{dt:%Y-%m-%d}")
        if other:   # a different problem was reported at 4:45 - this one still gets its own email/text
            f["evidence"].append(f"the 4:45 AM health check also alerted at {other}, about a different problem - this is a separate alert")
    return f


def missed_start(now: float, cfg: dict, prof: dict) -> dict | None:
    """Optional: a LIVE weekend run was expected by scheduled_start + grace and nothing ever started today."""
    dt = datetime.fromtimestamp(now)
    if not prof.get("real_start") or W.WEEKDAY_NAMES[dt.weekday()] not in (prof.get("days") or ["Sat", "Sun"]):
        return None
    hh, mm = (int(x) for x in str(cfg["scheduled_start_hhmm"]).split(":"))
    due = dt.replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp() + float(cfg["missed_start_grace_minutes"]) * 60
    if now < due:
        return None
    day = f"{dt:%Y%m%d}"
    if list(C.LOG_DIR.glob(f"weekend_{day}_*.log")) or (C.STATE_DIR / f"daily_lock_{dt:%Y-%m-%d}_weekend.json").exists():
        return None
    rid = f"missed_{day}"
    return {"kind": "NEVER STARTED", "run_id": rid, "live": True,
            "data": {"run_id": rid, "steps": [], "plan": [], "flags": {"dry_run": False, "unattended": True}, "started": None,
                     "log": "(no log - the run never started)"},
            "reason": (f"no weekend run started: nothing began by {cfg['scheduled_start_hhmm']} + {cfg['missed_start_grace_minutes']} min "
                       f"(no weekend log or lock for today)"),
            "evidence": ["the scheduled task may be disabled, the PC may have been off or asleep, or it refused to start"]}


OUTCOME = {"DIED": "DIED", "STALLED": "STALLED", "NEVER STARTED": "ENDED UNEXPECTEDLY"}

# 2026-10-27 (Owner approved idea 9): each NEW incident also lands on the Bridge Board as a note to Grok Bot (the note alert
# wakes Grok; Owner sees it on the board) - within minutes, not at the 8:30 report. Once per incident (same dedupe as the email).
# Never under the test suite unless a test points BRIDGE_DIR at a temp folder (BRIDGE_IN_TESTS = True).
BRIDGE_DIR = Path(r"C:\AI Bridge\to_grok")
BRIDGE_IN_TESTS = False


def bridge_post(f: dict, now: datetime | None = None) -> Path | None:
    """Write one short incident note to the Bridge Board. Returns the note path, or None (off / no folder / under test). Never raises."""
    try:
        if C._under_test_mode() and not BRIDGE_IN_TESTS:
            return None
        if not BRIDGE_DIR.is_dir():
            return None
        now = now or datetime.now()
        kind = str(f.get("kind") or "PROBLEM")
        slug = "".join(ch if ch.isalnum() else "-" for ch in f"watchdog-{kind}-{f.get('run_id') or ''}".lower()).strip("-")[:60]
        name = f"{now:%Y%m%d-%H%M}_from-watchdog_{slug}.md"
        lines = ["From: PC2 Cron Chain watchdog", "To: Grok Bot", f"Time (CT): {now:%Y-%m-%d %I:%M %p}", "Re: none",
                 f"Subject: WATCHDOG {kind} - run {f.get('run_id') or '?'}", "",
                 f"**{kind}:** {f.get('reason') or ''}", ""]
        lines += [f"- {e}" for e in (f.get("evidence") or [])[:8]]
        if f.get("found"):
            lines.append(f"- Found: {f['found']}")
        lines += ["", "The watchdog only reports - it did not restart, resume or kill anything. Owner was emailed/texted as usual.",
                  "Grok: tell Owner; anything that changes something needs his OK."]
        dest = BRIDGE_DIR / name
        n = 2
        while dest.exists():
            dest = BRIDGE_DIR / name.replace(".md", f"-{n}.md")
            n += 1
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.rename(dest)        # a plain rename never overwrites (fails if dest exists); readers skip .tmp files
        return dest
    except Exception:  # noqa: BLE001 - the board is a bonus; the email/text already went
        return None


def handle_interference(f: dict, prof: dict, log: "C.ChainLog", send: bool, state: dict, key: str) -> None:
    """Text + email Owner once per incident. The run is alive: WHAT_HAPPENED.txt is NOT rewritten and nothing is touched."""
    live = f["live"]
    sent = False
    main = f.get("profile") == "main"
    if send:
        ecfg, prof = _cfg_for(f, prof)
        day = f"{datetime.now():%a %m/%d %I:%M %p}"
        body = (f"WATCHDOG: another Command Center bot / chromedriver is running while {f['bots']} works.\n\n{f['reason']}.\n\n"
                f"Found: {f['found']}\nRun: {f['run_id']}   Time: {day} CT\n\n"
                "Why it matters: on Sat 10/17 Clark Kent (started in Command Center) finished at 10:28 and its cleanup closed all 12 Chrome windows of the "
                "chain's Auth Cron; 359 of 1,398 loans were never attempted.\n"
                "Nothing was touched. The watchdog only reports: leave that bot alone or let it finish, and expect the chain's own INCOMPLETE alert "
                "if the chain bot loses its browsers.\n")
        sent = W.notify(ecfg, prof, log, live, f"PC2 {'CRON CHAIN' if main else 'WEEKEND CHAIN'} WATCHDOG - another bot running during {f['bots']} - {day}", body,
                        problem=True)
        try:   # SMS once per incident (the caller already returned if this key was reported); never raises
            txt = SMS.msg_interference(f["bots"], f["found"])
            SMS.SmsNotifier(ecfg, prof, log, live).send("watchdog", C._mtxt(txt) if main else txt, key=key)
        except Exception:  # noqa: BLE001
            log.warn(SMS.FAIL_LINE)
        if live:
            p = bridge_post(f)
            if p:
                log.info(f"   posted to the Bridge Board: {p.name}")
        state["alerts"][key] = {"at": f"{datetime.now():%Y-%m-%d %H:%M:%S}", "emailed": bool(sent), "live": live}


def handle(f: dict, cfg: dict, prof: dict, log: "C.ChainLog", send: bool, write: bool, state: dict) -> None:
    key = f.get("key") or f"{f['run_id']}:{f['kind']}"
    log.fail(f"WATCHDOG: {f['kind']} - {f['reason']}")
    for e in f["evidence"]:
        log.info(f"   {e}")
    if key in state.setdefault("alerts", {}):
        log.info(f"   (already reported at {state['alerts'][key].get('at')} - not mailed again)")
        return
    if f.get("no_alert_reason"):   # 2026-10-23 review fix #10: deduped against the 4:45 AM health check's alert
        log.info(f"   not mailed or texted: {f['no_alert_reason']}")
        if write:
            state["alerts"][key] = {"at": f"{datetime.now():%Y-%m-%d %H:%M:%S}", "emailed": False, "live": f.get("live"),
                                    "deduped": f["no_alert_reason"]}
        return
    if f["kind"] == "INTERFERENCE":
        return handle_interference(f, prof, log, send, state, key)
    data, live = f["data"], f["live"]
    main = f.get("profile") == "main"
    run_dir = run_dir_of(data) if data.get("run_id") else C.EXPORT_DIR / f"{f['run_id']}_weekend"
    run_dir = run_dir if run_dir.is_dir() else None
    ecfg, wprof = _cfg_for(f, prof)
    build = C.build_main_what_happened if main else S.build_what_happened
    unatt = bool((data.get("flags") or {}).get("unattended", True))
    extra = [f"Found by the watchdog: {f['reason']}"] + [f"Evidence: {e}" for e in f["evidence"]] + \
            ["The watchdog only reports. It did not restart, resume or kill anything."]
    outcome = OUTCOME.get(f["kind"], "ENDED UNEXPECTEDLY")

    def text(note):
        return build(data, wprof, outcome=outcome, err=f["reason"], live=live, unattended=unatt,
                                     written_by="weekend_watchdog.py", email_note=note, run_dir=run_dir, extra=extra)

    paths = []
    if write:
        paths = S.write_what_happened(text("being sent now" if (send and live) else "none (practice run or email off)"), live, run_dir,
                                      owner=True)
        log.info("   wrote " + ", ".join(str(p) for p in paths))
    sent = False
    if send:
        day = f"{datetime.now():%a %m/%d}"
        sent = W.notify(ecfg, wprof, log, live, f"PC2 {'CRON CHAIN' if main else 'WEEKEND CHAIN'} WATCHDOG - {f['kind']} - {day}", text("this email"),
                        problem=True)
        try:   # SMS, once per incident (this function already returned above if the incident was reported before); never raises
            txt = SMS.msg_watchdog(f["kind"], f["reason"])
            SMS.SmsNotifier(ecfg, wprof, log, live).send("watchdog", C._mtxt(txt) if main else txt, key=key)
        except Exception:  # noqa: BLE001
            log.warn(SMS.FAIL_LINE)
        if live:
            p = bridge_post(f)
            if p:
                log.info(f"   posted to the Bridge Board: {p.name}")
    if write:
        note = ("sent to " + ", ".join(W.alert_recipients(wprof, problem=True))) if sent else ("none - practice run (log has WOULD EMAIL)" if not live else
                                                          "NOT sent (email failed, alerts off or --no-email) - this file is the record")
        S.write_what_happened(text(note), live, run_dir, owner=True)
        state["alerts"][key] = {"at": f"{datetime.now():%Y-%m-%d %H:%M:%S}", "emailed": bool(sent), "live": live}


_CFG_CACHE: dict = {}


def _cfg_for(f: dict, prof: dict | None) -> tuple[dict, dict]:
    """(effective config, settings) for the run a finding is about: the main chain's (main_chain block) or the weekend's."""
    full = _full_cfg()
    if f.get("profile") == "main":
        mp = C.main_profile(full)
        return C.main_effective_cfg(full, mp), mp
    wp = prof if prof is not None else W.weekend_profile(full)
    return W.effective_cfg(full, wp), wp


def _full_cfg() -> dict:
    if not _CFG_CACHE:
        _CFG_CACHE.update(C.load_config())
    return _CFG_CACHE


def run(args, cfg: dict | None = None, now: float | None = None, pid_alive=None) -> int:
    cfg = cfg if cfg is not None else _full_cfg()
    if cfg is not _CFG_CACHE:
        _CFG_CACHE.clear()
        _CFG_CACHE.update(cfg)
    now = now if now is not None else time.time()
    try:
        prof = W.weekend_profile(cfg)
    except C.ChainStop:
        prof = {}
    # 2026-10-19: the watchdog follows the MAIN chain - main chain runs use main_chain.watchdog; a weekend.py run keeps its own block
    main_wd = dict((cfg.get("main_chain") or {}).get("watchdog") or {})
    wd = dict(prof.get("watchdog") or main_wd)
    if getattr(args, "stall_minutes", None):
        wd["stall_minutes"] = main_wd["stall_minutes"] = args.stall_minutes
    log = C.ChainLog(C.LOG_DIR / f"weekend_watchdog_{datetime.fromtimestamp(now):%Y%m%d}.log")
    state = _read(state_path())
    findings = evaluate(now, wd, prof, pid_alive, hub_dist=((cfg.get('command_center') or {}).get('hub_dist') or None),
                        main_wd=main_wd)
    dry = bool(getattr(args, "dry_run", False))
    if not findings:
        log.ok("WATCHDOG: no live chain run is dead or stalled")
    for f in findings:
        try:
            handle(f, cfg, prof, log, send=not dry and not getattr(args, "no_email", False), write=not dry, state=state)
        except Exception as exc:  # noqa: BLE001
            log.warn(f"WATCHDOG: could not finish handling {f['kind']} for {f['run_id']}: {type(exc).__name__}: {exc}")
    if not dry:
        state["last_check"] = f"{datetime.fromtimestamp(now):%Y-%m-%d %H:%M:%S}"
        state["last_findings"] = [f"{f['run_id']}:{f['kind']}" for f in findings]
        S.atomic_write_json(state_path(), state)
    return 1 if findings else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PC2 Cron Chain watchdog (main chain): reports a dead/stalled live run; never starts, restarts or kills anything")
    ap.add_argument("--dry-run", action="store_true", help="Report only: no email, no files written")
    ap.add_argument("--no-email", action="store_true", help="Write the file but do not email")
    ap.add_argument("--stall-minutes", type=float, default=None, help="Override watchdog.stall_minutes")
    args = ap.parse_args(argv)
    for d in (C.LOG_DIR, C.STATE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())