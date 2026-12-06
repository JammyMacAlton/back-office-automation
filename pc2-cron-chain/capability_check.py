#!/usr/bin/env python3
"""
PC2 Cron Chain - CAPABILITY CHECK (2026-11-30, Owner: "the ultimate goal is to be able to run it on his computer and not
mine but still be able to fix and adjust anything").

Answers ONE question for the PC it runs on: can this PC run every part of the PC2 Cron Chain?  READ-ONLY:
  * never logs in anywhere, never starts a bot, never sends an email / text, never changes a task or a setting;
  * credentials are only checked for being SET - their values are never read out, printed or written;
  * the Excel check opens the workbook READ-ONLY in its OWN hidden Excel and closes only that Excel (by its process id).

Checks: Python + packages (chain, bots, refresh bot), Playwright's browser, Chrome, Command Center + every chain bot
(chain.locate_bot - the chain's own check), the PC2 Sheet Refresh Bot + its settings, the workbook (age, size, opens in
Excel), the websites the refresh downloads from (reachable, no sign-in), the email server (port open), the scheduled
tasks, free disk + memory.

Writes state\\capability_check_latest.json (+ state\\capability_check_<stamp>.json) and prints a summary.
The PC2 Link mirrors the latest report to the other PC, so Owner sees Ops Lead's result in his own panel.
  py -3 capability_check.py            # everything (the Excel check takes about a minute on the 340 MB workbook)
  py -3 capability_check.py --no-excel # skip the Excel open
Exit code: 0 = all PASS, 1 = a WARN, 2 = a FAIL.
"""
from __future__ import annotations

import argparse
import configparser
import ctypes
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
STATE = HERE / "state"
V5 = HERE / "panel_redesign_v5"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VERSION = "2026-11-30.2"
REFRESH_PKGS = ("win32com", "requests", "playwright")        # PC2 Sheet Refresh Bot requirements.txt (pywin32 = win32com)
CHAIN_PKGS = ("openpyxl",)                                    # dialer de-dupe / readers


def _r(cid: str, label: str, status: str, detail: str = "", **extra) -> dict:
    return {"id": cid, "label": label, "status": status, "detail": str(detail)[:400], **extra}


def chain_running() -> bool:
    """True while this PC's chain / weekend / dialer run is alive (the panel's own run-lock check)."""
    try:
        sys.path.insert(0, str(V5))
        import panel_logic as L
        return bool(L.run_lock_state(STATE, datetime.now()).get("alive"))
    except Exception:  # noqa: BLE001 - can't tell: treat as running (never risk a second copy mid-run)
        return True


def read_json(p: Path) -> dict:
    try:
        d = json.loads(Path(p).read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# ----------------------------------------------------------------------------- the checks (each returns a list of results)
def check_python(cfg: dict) -> list[dict]:
    out = [_r("python", "Python", "PASS", f"{sys.version.split()[0]} ({sys.executable})")]
    py = (cfg.get("command_center") or {}).get("python_cmd") or ["py", "-3"]
    mods = list((cfg.get("command_center") or {}).get("python_deps_required") or []) + list(REFRESH_PKGS) + list(CHAIN_PKGS)
    code = ("import importlib.util,json;"
            f"print(json.dumps({{m: importlib.util.find_spec(m) is not None for m in {sorted(set(mods))!r}}}))")
    try:
        cp = subprocess.run([*py, "-c", code], capture_output=True, text=True, timeout=90, creationflags=NO_WINDOW)
        found = json.loads((cp.stdout or "{}").strip().splitlines()[-1])
        missing = sorted(m for m, ok in found.items() if not ok)
        out.append(_r("python_packages", f"Python packages ({' '.join(py)})", "FAIL" if missing else "PASS",
                      ("missing: " + ", ".join(missing) + " - run INSTALL OR UPDATE SCRIPTED BOTS.bat") if missing
                      else f"{len(found)} present: " + ", ".join(sorted(found))))
    except Exception as exc:  # noqa: BLE001
        out.append(_r("python_packages", "Python packages", "FAIL", f"could not run {' '.join(py)}: {exc}"))
    pw = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    chromium = sorted(pw.glob("chromium-*")) if pw.is_dir() else []
    out.append(_r("playwright_browser", "Playwright browser (refresh downloads)", "PASS" if chromium else "FAIL",
                  chromium[-1].name if chromium else f"none in {pw} - run: py -3 -m playwright install chromium"))
    return out


def check_chrome() -> list[dict]:
    cands = [Path(os.environ.get(v, "")) / "Google" / "Chrome" / "Application" / "chrome.exe"
             for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    hit = next((c for c in cands if c.is_file()), None)
    if not hit:
        return [_r("chrome", "Google Chrome (Command Center bots)", "FAIL", "chrome.exe not found")]
    ver = ""
    try:
        ver = next((d.name for d in hit.parent.iterdir() if d.is_dir() and d.name[:1].isdigit()), "")
    except OSError:
        pass
    return [_r("chrome", "Google Chrome (Command Center bots)", "PASS", f"{hit} {ver}".strip())]


def check_command_center(cfg: dict) -> list[dict]:
    out = []
    hub = Path((cfg.get("command_center") or {}).get("hub_dist") or "")
    exe = hub / "Command Center.exe"
    out.append(_r("command_center", "Command Center (runs the bots)", "PASS" if exe.is_file() else "FAIL",
                  str(hub) if exe.is_file() else f"Command Center.exe not found in {hub}"))
    if not hub.is_dir():
        return out
    try:
        sys.path.insert(0, str(HERE))
        import chain as C                                          # the chain's OWN read-only bot check (locate_bot)
    except Exception as exc:  # noqa: BLE001
        out.append(_r("bots", "Chain bots", "FAIL", f"chain.py would not load: {exc}"))
        return out
    for bot_id, b in (cfg.get("bots") or {}).items():
        try:
            found = C.locate_bot(cfg, None, bot_id, None)
        except Exception as exc:  # noqa: BLE001
            out.append(_r(f"bot:{bot_id}", f"Bot: {b.get('name', bot_id)}", "FAIL", f"check failed: {exc}"))
            continue
        probs = [p for p in found.get("problems") or [] if "NOT confirmed" not in p]
        status = "FAIL" if probs else ("INFO" if not b.get("confirmed") else "PASS")
        detail = "; ".join(probs) if probs else (f"version {found.get('version')}" +
                                                  ("" if b.get("confirmed") else " (not confirmed - only ever dry-run)"))
        out.append(_r(f"bot:{bot_id}", f"Bot: {b.get('name', bot_id)}", status, detail, version=found.get("version")))
    return out


def _ini(path: Path) -> configparser.RawConfigParser:
    c = configparser.RawConfigParser()
    try:
        c.read(path, encoding="utf-8-sig")
    except (OSError, configparser.Error):
        pass
    return c


def check_refresh_bot(cfg: dict) -> tuple[list[dict], configparser.RawConfigParser, Path]:
    out = []
    rcfg = cfg.get("refresh") or {}
    bot = Path(rcfg.get("bot_dir") or (HERE.parent / "PC2 Sheet Refresh Bot"))
    ini_path = bot / "config.ini"
    if not (bot / "run.py").is_file():
        out.append(_r("refresh_bot", "PC2 Sheet Refresh Bot", "FAIL", f"run.py not found in {bot}"))
        return out, configparser.RawConfigParser(), bot
    ini = _ini(ini_path)
    if not ini.sections():
        out.append(_r("refresh_bot", "PC2 Sheet Refresh Bot", "FAIL", f"config.ini missing or unreadable: {ini_path}"))
        return out, ini, bot
    out.append(_r("refresh_bot", "PC2 Sheet Refresh Bot", "PASS", str(bot)))
    for section in ("privatecompany6", "privatecompany3", "privatecompany1"):            # the sources every full refresh downloads
        if not ini.has_section(section):
            out.append(_r(f"refresh_cfg:{section}", f"Refresh settings [{section}]", "FAIL", "section missing in config.ini"))
            continue
        cred = [k for k, v in ini.items(section) if any(w in k for w in ("user", "pass", "login", "email")) and not v.strip()]
        out.append(_r(f"refresh_cfg:{section}", f"Refresh settings [{section}]", "FAIL" if cred else "PASS",
                      ("empty: " + ", ".join(cred)) if cred else "present (values not read out)"))
    # Owner 11/30: PrivateCompany4 is part of the chain on every PC. The refresh reads the
    # file named in config.ini [privatecompany4] privatecompany4_config (default: this folder).
    sp_raw = ini.get("privatecompany4", "privatecompany4_config", fallback="").strip()
    privatecompany4 = Path(sp_raw) if sp_raw else HERE / "privatecompany4_config.ini"
    sp = _ini(privatecompany4)
    if not privatecompany4.is_file():
        sp_status, sp_detail = "FAIL", f"privatecompany4_config.ini not found: {privatecompany4} (the refresh would skip PrivateCompany4 BOB)"
    elif not sp.has_section("privatecompany4_login"):
        sp_status, sp_detail = "FAIL", f"[privatecompany4_login] missing in {privatecompany4}"
    else:
        empty = [k for k in ("email", "password") if not sp.get("privatecompany4_login", k, fallback="").strip()]
        sp_status = "FAIL" if empty else "PASS"
        sp_detail = ("empty: " + ", ".join(empty)) if empty else "email + password present (values not read out)"
    out.append(_r("refresh_cfg:privatecompany4", "PrivateCompany4 BOB login", sp_status, sp_detail))
    wb_ini = ini.get("paths", "workbook", fallback="").strip()
    wb_cfg = str(cfg.get("workbook_local_path") or "").strip()
    same = Path(wb_ini).resolve() == Path(wb_cfg).resolve() if (wb_ini and wb_cfg) else False
    out.append(_r("workbook_paths", "Chain + refresh use the same workbook", "PASS" if same else "FAIL",
                  wb_cfg if same else f"chain: {wb_cfg or '-'} / refresh: {wb_ini or '-'}"))
    return out, ini, bot


def check_workbook(cfg: dict, do_excel: bool, timeout: float = 300.0) -> list[dict]:
    out = []
    wb = Path(str(cfg.get("workbook_local_path") or ""))
    if not wb.is_file():
        return [_r("workbook", "Test PC2 workbook", "FAIL", f"not found: {wb}")]
    st = wb.stat()
    hours = (time.time() - st.st_mtime) / 3600
    out.append(_r("workbook", "Test PC2 workbook", "PASS" if hours < 30 else "WARN",
                  f"{st.st_size / 1e6:.0f} MB, last saved {datetime.fromtimestamp(st.st_mtime):%m/%d %I:%M %p} ({hours:.0f} h ago)"
                  + ("" if hours < 30 else " - older than a day; a refresh brings it up to date"), hours=round(hours, 1)))
    if not do_excel:
        out.append(_r("excel", "Excel opens the workbook", "INFO", "skipped (--no-excel)"))
        return out
    if chain_running():
        # the chain's Excel scripts find the workbook BY NAME in every Excel - a second (hidden) copy could be picked up
        out.append(_r("excel", "Excel opens the workbook", "INFO", "skipped - this PC's chain is running (never open a "
                      "second copy of the workbook while it runs); run the check again when it's idle"))
        return out
    res: dict = {}

    def work():
        excel = None
        try:
            import pythoncom
            import win32com.client
            import win32process
            pythoncom.CoInitialize()
            t0 = time.time()
            excel = win32com.client.DispatchEx("Excel.Application")      # its OWN Excel, never the user's
            res["pid"] = win32process.GetWindowThreadProcessId(excel.Hwnd)[1]
            excel.Visible = False
            excel.DisplayAlerts = False
            excel.AskToUpdateLinks = False
            book = excel.Workbooks.Open(str(wb), 0, True)                  # UpdateLinks=0, ReadOnly=True
            res["sheets"] = int(book.Worksheets.Count)
            res["open_s"] = round(time.time() - t0, 1)
            book.Close(False)
            res["ok"] = True
        except Exception as exc:  # noqa: BLE001
            res["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                if excel is not None:
                    excel.Quit()
            except Exception:  # noqa: BLE001
                pass
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        pid = res.get("pid")
        if pid:                                                    # only the Excel THIS check started
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
        out.append(_r("excel", "Excel opens the workbook", "FAIL", f"no answer in {int(timeout)} s (its own Excel was closed)"))
    elif res.get("ok"):
        out.append(_r("excel", "Excel opens the workbook", "PASS",
                      f"opened read-only in {res['open_s']} s, {res['sheets']} sheets (its own hidden Excel, closed again)"))
    else:
        out.append(_r("excel", "Excel opens the workbook", "FAIL", res.get("error") or "unknown error"))
    return out


def check_sites(ini: configparser.RawConfigParser, timeout: float = 15.0) -> list[dict]:
    """The websites the refresh downloads from - reachable over HTTPS (no sign-in, nothing posted)."""
    hosts: dict[str, str] = {}
    for section in ini.sections():
        for k, v in ini.items(section):
            if k.endswith("url") and v.strip().startswith("http"):
                u = urlparse(v.strip())
                hosts.setdefault(f"{u.scheme}://{u.netloc}/", section)
    out = []
    for base, section in sorted(hosts.items()):
        optional = section == "privatecompany4"
        try:
            req = urllib.request.Request(base, method="GET", headers={"User-Agent": "PC2-capability-check"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code                                         # any HTTP answer = the site is reachable
        except Exception as exc:  # noqa: BLE001
            out.append(_r(f"site:{base}", f"Website {urlparse(base).netloc}", "WARN" if optional else "FAIL",
                          f"not reachable: {type(exc).__name__}: {exc}"))
            continue
        out.append(_r(f"site:{base}", f"Website {urlparse(base).netloc}", "PASS", f"answers (HTTP {code})"))
    return out


def check_email(ini: configparser.RawConfigParser, timeout: float = 10.0) -> list[dict]:
    """The email server the chain's alerts use: is its port open? (No sign-in, nothing sent.)"""
    smtp_cfg = Path(ini.get("alerts", "smtp_config", fallback="").strip()) if ini.has_section("alerts") else None
    if not smtp_cfg or not smtp_cfg.is_file():
        return [_r("email", "Email server (alerts)", "WARN", f"alert email settings not found ({smtp_cfg or 'no [alerts] smtp_config'})")]
    c = _ini(smtp_cfg)
    sec = next((s for s in c.sections() if s.lower() in ("email", "smtp")), None)
    host = port = ""
    if sec:
        host = next((c.get(sec, k) for k in ("smtp_host", "smtp_server", "host") if c.get(sec, k, fallback="").strip()), "")
        port = next((c.get(sec, k) for k in ("smtp_port", "port") if c.get(sec, k, fallback="").strip()), "587")
        login_set = all(c.get(sec, k, fallback="").strip() for k in ("smtp_user", "smtp_password"))
    if not host:
        return [_r("email", "Email server (alerts)", "WARN", f"no smtp_host in [{sec or 'email'}] of {smtp_cfg}")]
    if not login_set:
        return [_r("email", "Email server (alerts)", "FAIL", f"smtp_user / smtp_password empty in {smtp_cfg.name}")]
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            pass
        return [_r("email", "Email server (alerts)", "PASS", f"{host}:{port} open (nothing sent)")]
    except Exception as exc:  # noqa: BLE001
        return [_r("email", "Email server (alerts)", "FAIL", f"{host}:{port} not reachable: {exc}")]


def check_tasks() -> list[dict]:
    try:
        sys.path.insert(0, str(V5))
        sys.path.insert(0, str(HERE / "pc2_link"))
        import actions as A
        import link_local as LC
        names = [str(n) for n in (LC.load_config().get("remote_tasks") or [])] + ["PC2 Link"]
        states = A.task_states(names)
    except Exception as exc:  # noqa: BLE001
        return [_r("tasks", "Scheduled tasks", "WARN", f"could not read Task Scheduler: {exc}")]
    missing = [n for n, s in states.items() if s.get("state") == "MISSING"]
    on = [n for n, s in states.items() if s.get("state") in ("Ready", "Running", "Queued")]
    return [_r("tasks", "Scheduled tasks installed", "FAIL" if missing else "PASS",
               ("missing: " + ", ".join(missing)) if missing else f"all {len(states)} installed; ON: {', '.join(on) or 'none'}",
               states={n: s.get("state") for n, s in states.items()})]


def check_machine() -> list[dict]:
    out = []
    try:
        free = shutil.disk_usage(str(HERE)).free / 1e9
        out.append(_r("disk", "Free disk", "PASS" if free > 10 else "WARN", f"{free:.0f} GB free"))
    except OSError as exc:
        out.append(_r("disk", "Free disk", "WARN", str(exc)))

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    try:
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        avail = m.ullAvailPhys / 1e9
        out.append(_r("memory", "Free memory", "PASS" if avail > 4 else "WARN",
                      f"{avail:.1f} GB free of {m.ullTotalPhys / 1e9:.0f} GB (Excel needs about 3 GB for the workbook)"))
    except Exception as exc:  # noqa: BLE001
        out.append(_r("memory", "Free memory", "WARN", str(exc)))
    return out


# ----------------------------------------------------------------------------- run
def run(do_excel: bool = True) -> dict:
    cfg = read_json(HERE / "config.json")
    started = datetime.now()
    results: list[dict] = []
    if not cfg:
        results.append(_r("config", "Chain settings (config.json)", "FAIL", f"missing or unreadable: {HERE / 'config.json'}"))
    else:
        results.append(_r("config", "Chain settings (config.json)", "PASS",
                          f"weekday chain {'LIVE' if cfg.get('real_start') else 'TEST'}", live=bool(cfg.get("real_start"))))
        results += check_python(cfg)
        results += check_chrome()
        results += check_command_center(cfg)
        rres, ini, _bot = check_refresh_bot(cfg)
        results += rres
        results += check_workbook(cfg, do_excel)
        results += check_sites(ini)
        results += check_email(ini)
    results += check_tasks()
    results += check_machine()
    counts = {s: sum(1 for r in results if r["status"] == s) for s in ("PASS", "WARN", "FAIL", "INFO")}
    overall = "FAIL" if counts["FAIL"] else ("WARN" if counts["WARN"] else "PASS")
    return {"host": (os.environ.get("COMPUTERNAME") or socket.gethostname()).upper(), "user": os.environ.get("USERNAME"),
            "version": VERSION, "started": started.isoformat(timespec="seconds"),
            "finished": datetime.now().isoformat(timespec="seconds"), "overall": overall, "counts": counts, "results": results}


def main() -> int:
    ap = argparse.ArgumentParser(description="Can this PC run every part of the PC2 Cron Chain? (read-only)")
    ap.add_argument("--no-excel", action="store_true", help="skip opening the workbook in Excel")
    a = ap.parse_args()
    print(f"PC2 Cron Chain capability check {VERSION} - read-only (no logins, no bots, no emails)\n", flush=True)
    rep = run(do_excel=not a.no_excel)
    mark = {"PASS": "  OK  ", "WARN": " WARN ", "FAIL": " FAIL ", "INFO": " info "}
    for r in rep["results"]:
        print(f"[{mark[r['status']]}] {r['label']}: {r['detail']}", flush=True)
    print(f"\nOverall: {rep['overall']}  ({rep['counts']})", flush=True)
    STATE.mkdir(exist_ok=True)
    body = json.dumps(rep, indent=1)
    (STATE / f"capability_check_{datetime.now():%Y%m%d_%H%M%S}.json").write_text(body, encoding="utf-8")
    tmp = STATE / "capability_check_latest.json.tmp"
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, STATE / "capability_check_latest.json")
    print(f"Saved: {STATE / 'capability_check_latest.json'}", flush=True)
    return {"PASS": 0, "WARN": 1}.get(rep["overall"], 2)


if __name__ == "__main__":
    sys.exit(main())
