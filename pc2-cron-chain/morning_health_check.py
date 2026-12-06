#!/usr/bin/env python3
"""
PC2 Cron Chain - 4:45 AM MORNING HEALTH CHECK (2026-10-23, Owner: fix #2 after the Fri 10/23 H: drive hang).  Stdlib only.

What happened on 10/23: the Card Vault USB drive (H:) started failing at 12:44 AM and jammed the PC. Nothing noticed until the 5:05 AM
chain's Excel check timed out and the chain stopped - silently, as far as Owner was concerned. This check runs at 4:45 AM (task
'PC2 Morning Health Check', pythonw - no window), finishes in well under 5 minutes, and answers four questions BEFORE the chain starts:

  1. Is H: connected and readable?          (in a background thread with a time limit - a dead drive cannot hang this check)
  2. Do new programs start quickly?          (times 'cmd /c exit' and 'powershell -Command exit', windowless, with a time limit)
  3. Is there free memory?
  4. Are console processes piling up?       (counts powershell / pwsh / cmd / conhost and how many are older than 30 min)
  5. Is Test PC2 open in Excel?               (2026-10-23, report only, never FAIL / never an alert: the chain opens it itself)

It writes state\\health\\morning_health_<date>.json (+ morning_health_latest.json) and logs\\morning_health_<date>.log. The chain's
pre-flight reads that file and logs it; the Grok Bot morning routine (5 AM onward) reads it and reports in chat.
ALERT: when a check FAILS it emails Owner (Bot_Report SMTP, the chain's own channel and guard - weekend.notify) and texts the
Command Center list through sms_notify.py, which skips texts in quiet hours (21:00-07:00 - so at 4:45 the text is skipped and the
email still goes out, exactly like the chain).
REPORT ONLY (Owner, 10/23: "close only the process IDs it started itself, never anything by name. Your Excel, your Chrome and
Command Center all run on that same PC."): this check never ends a process it found by looking. The only processes it ever ends
are its own two timing children ('cmd /c exit', 'powershell -Command exit') if they hang past their limit (procsafe.run, by the
pid it started). It NEVER starts, queues or restarts a bot.

  pyw -3 morning_health_check.py             # what the 4:45 AM task runs
  py -3 morning_health_check.py --dry-run    # look only: no email/text; writes ..._dryrun.json
Exit code: 0 = PASS, 1 = WARN, 2 = FAIL.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import procsafe as PS

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent

DEFAULTS = {
    "drive_root": "H:\\", "drive_read_file": "H:\\README.txt", "drive_folders": ["H:\\Ledger", "H:\\Card Vault"],
    "drive_timeout_s": 20, "vault_config": r"C:\CCVault\config.ini",
    "spawn_warn_s": 5.0, "spawn_fail_s": 20.0, "ps_spawn_warn_s": 10.0, "ps_spawn_fail_s": 30.0,
    "min_free_mem_mb": 1024, "warn_free_mem_mb": 2048,
    "shell_warn_count": 25, "old_shell_min": 30, "old_shell_warn_count": 5,
    "hard_limit_s": 420,
}
COUNTED = ("powershell.exe", "pwsh.exe", "cmd.exe", "conhost.exe")


def state_dir() -> Path:
    import chain as C
    return C.STATE_DIR / "health"


def log_dir() -> Path:
    import chain as C
    return C.LOG_DIR


# ----------------------------------------------------------------------------- the four checks (each returns a dict, never raises)
def check_drive(cfg: dict) -> dict:
    ok, detail = PS.probe_path(cfg["drive_root"], cfg["drive_timeout_s"], read_file=cfg.get("drive_read_file") or None)
    out = {"name": "H: drive", "status": "PASS" if ok else "FAIL", "detail": detail}
    if not ok:
        out["detail"] += ". The Card Vault / Notes Scraper will refuse to start and the PC can hang on it: re-seat the drive or its cable"
        return out
    slow = []
    for f in cfg.get("drive_folders") or []:
        fok, fd = PS.probe_path(f, cfg["drive_timeout_s"])
        if not fok:
            out["status"], out["detail"] = "FAIL", fd
            return out
        slow.append(fd)
    want = _bound_serial(cfg.get("vault_config"))
    if want:
        have = _volume_serial(cfg["drive_root"], cfg["drive_timeout_s"])
        if have and have != want:
            out["status"] = "FAIL"
            out["detail"] = f"H: is a different drive (serial {have}, the Card Vault is bound to {want})"
            return out
        out["serial"] = "matches the Card Vault's bound drive" if have == want else "could not be read"
    out["folders"] = slow
    return out


def _bound_serial(path) -> str:
    try:
        import configparser
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(path, encoding="utf-8")
        return (cp.get("storage", "volume_serial", fallback="") or "").strip().upper()
    except Exception:  # noqa: BLE001
        return ""


def _volume_serial(root: str, timeout: float) -> str:
    if os.name != "nt":
        return ""
    box: dict = {}

    def work():
        import ctypes
        from ctypes import wintypes
        s = wintypes.DWORD()
        if ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, ctypes.byref(s), None, None, None, 0):
            box["s"] = f"{s.value:08X}"

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(timeout)
    return box.get("s", "")


def time_spawn(cmd: list[str], warn_s: float, fail_s: float, label: str, runner=None) -> dict:
    runner = runner or PS.run
    t0 = time.time()
    try:
        runner(cmd, timeout=fail_s)
        secs = time.time() - t0
        st = "PASS" if secs < warn_s else ("WARN" if secs < fail_s else "FAIL")
        return {"name": label, "status": st, "seconds": round(secs, 2),
                "detail": f"started and finished in {secs:.1f}s (warn at {warn_s:g}s, fail at {fail_s:g}s)"}
    except subprocess.TimeoutExpired:
        return {"name": label, "status": "FAIL", "seconds": None,
                "detail": f"did not finish within {fail_s:g}s - new programs are stalling (this is what stopped the chain on 10/23); "
                          f"the stuck one was ended"}
    except Exception as exc:  # noqa: BLE001
        return {"name": label, "status": "FAIL", "seconds": None, "detail": f"could not start: {type(exc).__name__}: {exc}"[:200]}


def check_memory(cfg: dict) -> dict:
    if os.name != "nt":
        return {"name": "free memory", "status": "PASS", "detail": "not Windows (skipped)"}
    try:
        import ctypes
        from ctypes import wintypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        free_mb = m.ullAvailPhys / 1048576
        st = "FAIL" if free_mb < cfg["min_free_mem_mb"] else ("WARN" if free_mb < cfg["warn_free_mem_mb"] else "PASS")
        return {"name": "free memory", "status": st, "free_mb": int(free_mb), "load_pct": int(m.dwMemoryLoad),
                "detail": f"{free_mb:,.0f} MB free of {m.ullTotalPhys / 1048576:,.0f} MB ({m.dwMemoryLoad}% in use)"}
    except Exception as exc:  # noqa: BLE001
        return {"name": "free memory", "status": "WARN", "detail": f"could not read: {type(exc).__name__}"}


def check_processes(cfg: dict, now: float, procs=None, started=PS.created_at) -> dict:
    """REPORT ONLY: how many console processes there are and how many are older than old_shell_min. Ends nothing."""
    procs = PS.process_list() if procs is None else procs
    counts = {n: 0 for n in COUNTED}
    old = []
    for pid, _pp, name in procs:
        low = name.lower()
        if low not in counts:
            continue
        counts[low] += 1
        t = started(pid)
        if t is not None and (now - t) / 60 >= cfg["old_shell_min"]:
            old.append({"pid": pid, "name": name, "age_min": round((now - t) / 60)})
    total = sum(counts.values())
    old.sort(key=lambda d: -d["age_min"])
    st = "WARN" if (total >= cfg["shell_warn_count"] or len(old) >= cfg["old_shell_warn_count"]) else "PASS"
    detail = (f"{total} console processes ({', '.join(f'{k} {v}' for k, v in counts.items())}); {len(old)} older than "
              f"{cfg['old_shell_min']} min" + (": " + "; ".join(f"{o['name']} pid {o['pid']} {o['age_min']} min" for o in old[:8]) if old else "")
              + ". Report only - nothing was closed (only Owner or the program that started them may close them)")
    if not procs:
        st, detail = "WARN", "could not read the Windows process list"
    return {"name": "console processes", "status": st, "counts": counts, "old": old[:20], "detail": detail}


def check_test_pc2(cfg: dict, excel_state=None, owner_files=None, write_locked=None) -> dict:
    """2026-10-23 (Owner chose 'Have the chain open Test PC2 itself if it isn't open'): REPORT ONLY - is Test PC2 open in Excel right
    now? Process list + owner file + write-lock probe (the chain's own pre-flight evidence; nothing is sent to Excel, nothing is
    opened). Never FAIL, so it never sends an alert: PASS = open, WARN = not open (the 5:05 AM chain opens it itself) or unknown."""
    name = "Test PC2 open in Excel"
    try:
        import chain as C
        import weekend as W
        excel_state = excel_state or W.excel_state
        owner_files = owner_files or W.workbook_owner_files
        write_locked = write_locked or W.workbook_write_locked
        wb = Path(cfg.get("workbook_path") or "")
        if not cfg.get("workbook_path"):
            full = C.load_config()
            prof = C.main_profile(full)
            wb = Path(C.main_effective_cfg(full, prof).get("workbook_local_path") or "")
        if not wb.is_file():
            return {"name": name, "status": "WARN", "open": None,
                    "detail": f"workbook file NOT FOUND at {wb} - the 5:05 AM chain cannot open it and will stop at pre-flight"}
        ex = excel_state()
        if ex.get("running") is None:
            return {"name": name, "status": "WARN", "open": None, "detail": f"could not look at Excel ({str(ex.get('error'))[:120]})"}
        ev = []
        if ex.get("running"):
            stem = wb.stem.lower()
            if any(stem in (t or "").lower() for t in ex.get("titles") or []):
                ev.append("window title")
            if owner_files(wb):
                ev.append("owner file")
            if write_locked(wb):
                ev.append("held open for editing")
        if ev:
            hung = "" if ex.get("all_responding") else " - but Excel is NOT RESPONDING right now"
            return {"name": name, "status": "PASS" if not hung else "WARN", "open": True,
                    "detail": f"Test PC2 is open ({', '.join(ev)}){hung}"}
        why = "Excel is not running" if not ex.get("running") else "Excel is running without Test PC2"
        return {"name": name, "status": "WARN", "open": False,
                "detail": (f"Test PC2 is NOT open ({why}) - the 5:05 AM chain opens it itself (about 1 min to load the "
                           f"{wb.stat().st_size / 1e6:,.0f} MB file, then it waits until Excel is ready). Report only")}
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "status": "WARN", "open": None, "detail": f"could not check: {type(exc).__name__}: {str(exc)[:120]}"}


def chain_is_running() -> bool:
    try:
        import chain as C
        info = json.loads(C.RUNNING_FILE.read_text(encoding="utf-8"))
        pid = int(info.get("pid") or 0)
        return bool(pid) and any(p == pid for p, _, _ in PS.process_list())
    except Exception:  # noqa: BLE001
        return False


# ----------------------------------------------------------------------------- status file + alert
def overall(checks: list[dict]) -> str:
    sts = [c.get("status") for c in checks]
    return "FAIL" if "FAIL" in sts else ("WARN" if "WARN" in sts else "PASS")


def status_paths(day: str, dry: bool) -> tuple[Path, Path]:
    d = state_dir()
    suffix = "_dryrun" if dry else ""
    return d / f"morning_health_{day}{suffix}.json", d / f"morning_health_latest{suffix}.json"


def write_status(data: dict, dry: bool) -> list[Path]:
    day_p, latest_p = status_paths(data["date"], dry)
    day_p.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(data, indent=2)
    for p in (day_p, latest_p):
        tmp = p.with_suffix(".tmp")
        tmp.write_text(txt, encoding="utf-8")
        os.replace(tmp, p)
    return [day_p, latest_p]


def summary_text(data: dict) -> str:
    lines = [f"PC2 MORNING HEALTH CHECK {data['result']} - {data['when']} CT on {data['pc']} (check v{data['version']})", ""]
    for c in data["checks"]:
        lines.append(f"  {c['status']:<4}  {c['name']}: {c.get('detail', '')}")
    lines += ["", data["what_it_means"], "", "Nothing was started. This check never starts, queues or restarts a bot."]
    return "\n".join(lines)


def what_it_means(data: dict) -> str:
    if data["result"] == "PASS":
        return "All clear for the 5:05 AM chain."
    bad = [c["name"] for c in data["checks"] if c["status"] == "FAIL"]
    if bad:
        return ("The 5:05 AM chain will probably stall or fail its pre-flight (" + ", ".join(bad) + "). Fix first: if H: is missing, "
                "re-seat the Samsung drive / cable; if programs start slowly, restart HUB-PC (save Excel first).")
    return "Warnings only - the chain should still run; worth a look."


def alert(data: dict, log) -> dict:
    """Email (always, when FAIL) + text (skipped in quiet hours by sms_notify). Uses the chain's own channels and guards."""
    res = {"email": False, "text": False}
    try:
        import chain as C
        import sms_notify as SMS
        import weekend as W
        full = C.load_config()
        prof = C.main_profile(full)
        ecfg = C.main_effective_cfg(full, prof)
        subj, body = C._snapshot(f"PC2 MORNING HEALTH CHECK {data['result']} - {data['when']}", summary_text(data), lambda SE: SE.health(data))
        res["email"] = bool(W.notify(ecfg, prof, log, True, subj, body))
        bad = "; ".join(f"{c['name']} {c['status']}" for c in data["checks"] if c["status"] != "PASS")
        res["text"] = bool(SMS.SmsNotifier(ecfg, prof, log, True).send(
            "health", f"PC2 4:45 health check {data['result']}: {bad}"[:150], key=f"health:{data['date']}"))
    except Exception as exc:  # noqa: BLE001
        log.warn(f"health alert could not be sent: {type(exc).__name__}: {str(exc)[:160]}")
    return res


def run(args, cfg: dict | None = None, checks_fn=None, alert_fn=alert, now: float | None = None) -> int:
    import chain as C
    cfg = {**DEFAULTS, **(cfg or {})}
    now = now or time.time()
    dry = bool(getattr(args, "dry_run", False))
    dt = datetime.fromtimestamp(now)
    log = C.ChainLog(log_dir() / f"morning_health_{dt:%Y%m%d}.log")
    log.info(f"MORNING HEALTH CHECK v{VERSION} start on {os.environ.get('COMPUTERNAME') or socket.gethostname()} "
             f"({'LOOK ONLY - no alert' if dry else 'normal'}; report only - it never closes a process it did not start)")
    running = chain_is_running()
    if checks_fn is None:
        checks = [check_drive(cfg),
                  time_spawn(["cmd", "/c", "exit", "0"], cfg["spawn_warn_s"], cfg["spawn_fail_s"], "new program start (cmd)"),
                  time_spawn(["powershell", "-NoProfile", "-NonInteractive", "-Command", "exit 0"], cfg["ps_spawn_warn_s"],
                             cfg["ps_spawn_fail_s"], "new program start (PowerShell)"),
                  check_memory(cfg),
                  check_processes(cfg, now),
                  check_test_pc2(cfg)]
    else:
        checks = checks_fn(cfg, now, dry, running)
    for c in checks:
        (log.ok if c["status"] == "PASS" else (log.warn if c["status"] == "WARN" else log.fail))(f"{c['name']}: {c.get('detail', '')}")
    data = {"result": overall(checks), "date": f"{dt:%Y-%m-%d}", "when": f"{dt:%a %m/%d %I:%M %p}", "at": dt.isoformat(timespec="seconds"),
            "pc": os.environ.get("COMPUTERNAME") or socket.gethostname(), "version": VERSION, "dry_run": dry,
            "chain_running": running, "checks": checks, "took_s": round(time.time() - now, 1),
            "changed": "nothing (report only)"}
    data["what_it_means"] = what_it_means(data)
    data["alert"] = {"sent": False, "sent_at": None, "email": False, "text": False,
                     "why": "not needed (no FAIL)" if data["result"] != "FAIL" else ""}
    prev = already_alerted(data["date"])
    if data["result"] == "FAIL":
        if dry:
            data["alert"]["why"] = "look-only run: WOULD EMAIL Owner"
            log.dry("WOULD EMAIL Owner + text (quiet hours apply): " + data["what_it_means"])
        elif prev:
            data["alert"].update(sent=True, sent_at=prev, why=f"already alerted this morning at {prev} - not sent again")
            log.info(f"health alert already sent today at {prev} - not sent again")
        else:
            res = alert_fn(data, log) or {}
            data["alert"].update(res)
            if res.get("email") or res.get("text"):
                data["alert"].update(sent=True, sent_at=datetime.now().isoformat(timespec="seconds"), why="FAIL")
            else:
                data["alert"]["why"] = "FAIL, but the email/text could not be sent (see the log)"
    elif prev:   # keep the morning's record when a later re-run passes
        data["alert"].update(sent=True, sent_at=prev, why=f"alerted earlier this morning at {prev}")
    paths = write_status(data, dry)
    log.info(f"MORNING HEALTH CHECK {data['result']} in {data['took_s']}s - status {paths[0]}")
    return {"PASS": 0, "WARN": 1}.get(data["result"], 2)


def already_alerted(day: str) -> str | None:
    """sent_at of an alert this check already sent on `day` (from its own status file), else None. Other alerts can use it to dedupe."""
    try:
        d = json.loads(status_paths(day, False)[0].read_text(encoding="utf-8"))
        a = d.get("alert") or {}
        return a.get("sent_at") if a.get("sent") else None
    except Exception:  # noqa: BLE001
        return None


def read_status_for_chain(day: str | None = None) -> tuple[str, str]:
    """For the chain's pre-flight: ('ok'|'warn'|'info', one line). Read-only."""
    day = day or f"{datetime.now():%Y-%m-%d}"
    p, _ = status_paths(day, False)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "info", f"no 4:45 AM health check result for {day} (task 'PC2 Morning Health Check' did not run or could not start)"
    except Exception as exc:  # noqa: BLE001
        return "info", f"4:45 AM health check file unreadable: {type(exc).__name__}"
    bad = [f"{c.get('name')} {c.get('status')}: {c.get('detail', '')}"[:160] for c in d.get("checks") or [] if c.get("status") != "PASS"]
    line = f"4:45 AM health check {d.get('result')} at {d.get('when')}" + (" - " + " | ".join(bad) if bad else "")
    return ("ok" if d.get("result") == "PASS" else "warn"), line


def _hard_limit(seconds: float) -> None:
    """Belt and braces: if the whole check is somehow still going after `seconds`, write what we know and exit."""
    def fire():
        try:
            import chain as C
            C.ChainLog(log_dir() / f"morning_health_{datetime.now():%Y%m%d}.log").fail(
                f"MORNING HEALTH CHECK did not finish within {seconds:g}s - exiting (the PC is very slow)")
        finally:
            os._exit(3)
    t = threading.Timer(seconds, fire)
    t.daemon = True
    t.start()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="PC2 Cron Chain 4:45 AM health check (H:, program start time, memory, stuck checks)")
    ap.add_argument("--dry-run", action="store_true", help="look only: no email/text, writes *_dryrun.json")
    args = ap.parse_args(argv)
    _hard_limit(DEFAULTS["hard_limit_s"])
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
