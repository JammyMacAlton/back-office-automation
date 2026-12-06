#!/usr/bin/env python3
"""
SMS alerts for the PC2 Cron Chain WEEKEND profile (built 2026-10-16 for Owner).

Used by weekend.py (the run) and weekend_watchdog.py (stall / died). Stdlib + the `twilio` package (already required by the bots).

WHERE THE SETTINGS COME FROM  (single source of truth = the Command Center's own Twilio notification settings; nothing is copied here)
  config.json  profiles.weekend.notify.sms.settings_rel  ->  <Command Center hub>\\bots\\PrivateCompany2 Collection Cron\\config.ini
    [twilio] notify_phones   = the Command Center notify list (the same numbers the fleet's completion texts go to)
    [twilio] env_file        = .env next to that config.ini  ->  TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TWILIO_PHONE_NUMBER
  Both are read AT SEND TIME, so changing the list or credentials in the Command Center applies to the next text with no edit here.
  The lookup order for credentials is the Command Center's own (bot .env, bot root .env, hub root .env).

RULES
  * Practice / dry runs and unit tests NEVER send - they log "WOULD TEXT: ...".
  * A send failure never raises, never stops the chain and cannot hold it up for long: a hard time limit per event, and after two
    failed events in a row the rest of the run stops trying. The only thing logged is "sms failed" (no error text, no numbers, no keys).
  * Phones are only ever logged masked (***1234), message SIDs masked (SM...abcd). Credentials are never logged or copied.
  * Messages are short (<160 chars) and carry counts and step names only - never card data.
  * Each event is sent once per run (dedupe by key).

CLI (the only things that read the settings outside a chain run):
  py -3 sms_notify.py --check      read-only: how many recipients / are the credentials present (masked); sends nothing
  py -3 sms_notify.py --confirm    sends ONE 'PC2 Cron Chain alerts connected' text to every recipient, records the result in
                                   state\\sms_confirm.json (masked); refuses to send a second time
"""
from __future__ import annotations

import configparser
import json
import re
import sys
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
try:                         # 2026-11-30: texts from a PC that is not Owner's start with "[Ops Lead's PC] " (top-level import:
    import pc_label as _PCL  # never inside a function - see memory 'no lazy imports in bot modules')
except Exception:  # noqa: BLE001
    _PCL = None
MAX_LEN = 159
CONFIRM_TEXT = "PC2 Cron Chain alerts connected"
EVENTS = ("started", "refresh_done", "bot_started", "bot_finished", "finished", "stopped", "retry_wait", "watchdog")
FAIL_LINE = "sms failed"
MAX_CONSECUTIVE_FAILURES = 2

CLOCK = None               # tests may inject a fixed clock: callable() -> datetime (quiet hours)
CLIENT_FACTORY = None      # tests inject a fake: callable(account_sid, auth_token, timeout) -> client with .messages.create(...)
FORCE_REAL = False         # only the CLI sets this; it is what allows a real send from a process that has unittest loaded


# ----------------------------------------------------------------------------- masking / small helpers
def mask_phone(raw: str) -> str:
    d = "".join(ch for ch in str(raw) if ch.isdigit())
    return "***" + d[-4:] if len(d) >= 4 else "***"


def mask_sid(sid: str) -> str:
    s = str(sid or "")
    return (s[:2] + "..." + s[-4:]) if len(s) > 8 else "..."


def clean(text: str) -> str:
    """One short plain line: no control characters, collapsed spaces, <160 chars (cut with '...')."""
    t = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(text))).strip()
    return t if len(t) <= MAX_LEN else t[:MAX_LEN - 3].rstrip() + "..."


def _under_test() -> bool:
    return "unittest" in sys.modules or "pytest" in sys.modules


def _normalize_phone(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    return raw.strip()


def _dotenv(path: Path) -> dict:
    out: dict = {}
    try:
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _ini(path: Path):
    """The Command Center tolerates bare KEY=value lines before the first [section]; so do we."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    keep, seen = [], False
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            seen = True
        if not seen and s and not s.startswith("#") and "=" in s:
            continue
        keep.append(line)
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.read_string("\n".join(keep))
    return cp


# ----------------------------------------------------------------------------- quiet hours (2026-10-22, Owner)
# config.json top-level "sms_quiet_hours": {"enabled": true, "start": "21:00", "end": "07:00"} (local time, may cross midnight).
# A text that would go out inside the window is SKIPPED (logged, never held or sent later). Emails are not affected.
def _hhmm(v: str) -> int:
    h, m = str(v).strip().split(":")
    return int(h) * 60 + int(m)


def in_quiet_hours(qcfg, now: datetime | None = None) -> bool:
    """True when `now` (default: the clock) is inside the quiet window. Missing / disabled / unreadable setting = False."""
    try:
        if not isinstance(qcfg, dict) or not qcfg.get("enabled", True):
            return False
        start, end = _hhmm(qcfg["start"]), _hhmm(qcfg["end"])
        t = now or (CLOCK() if CLOCK else datetime.now())
        m = t.hour * 60 + t.minute
        return (start <= m < end) if start < end else (m >= start or m < end)
    except Exception:  # noqa: BLE001
        return False


def quiet_label(qcfg) -> str:
    try:
        return f"{qcfg['start']}-{qcfg['end']}" if isinstance(qcfg, dict) and qcfg.get("enabled", True) else "off"
    except Exception:  # noqa: BLE001
        return "off"


# ----------------------------------------------------------------------------- settings (read at send time)
def load_settings(sms_cfg: dict, hub_dist) -> dict:
    """{'phones': [+1...], 'sid', 'token', 'from', 'source'}. Raises on anything missing (callers swallow). Never logs values."""
    cfg_path = Path(hub_dist) / str(sms_cfg.get("settings_rel") or "")
    cp = _ini(cfg_path)
    if not cp.has_section("twilio"):
        raise FileNotFoundError("no [twilio] section")
    raw = cp.get("twilio", "notify_phones", fallback="").strip() or cp.get("twilio", "notify_phone", fallback="").strip()
    phones: list = []
    for part in raw.replace("\n", ",").split(","):
        if part.strip():
            n = _normalize_phone(part)
            if n and n not in phones:
                phones.append(n)
    env_name = cp.get("twilio", "env_file", fallback="").strip() or ".env"
    bot_dir = cfg_path.parent
    candidates = [bot_dir / env_name, bot_dir / ".env", Path(hub_dist) / ".env"]
    env: dict = {}
    seen: set = set()
    for c in candidates:
        key = str(c).lower()
        if key in seen:
            continue
        seen.add(key)
        for k, v in _dotenv(c).items():
            if v and not env.get(k):
                env[k] = v
    return {"phones": phones,
            "sid": cp.get("twilio", "account_sid", fallback="").strip() or env.get("TWILIO_ACCOUNT_SID", ""),
            "token": cp.get("twilio", "auth_token", fallback="").strip() or env.get("TWILIO_AUTH_TOKEN", ""),
            "from": cp.get("twilio", "from_number", fallback="").strip() or env.get("TWILIO_PHONE_NUMBER", ""),
            "source": str(sms_cfg.get("settings_rel") or "")}


def check(ecfg: dict, prof: dict) -> tuple:
    """(ok, one masked line) - read-only, for the pre-flight and the CLI. Sends nothing."""
    cfg = ((prof.get("notify") or {}).get("sms") or {})
    if not cfg.get("enabled"):
        return False, "SMS alerts are switched off in config (profiles.weekend.notify.sms.enabled)"
    try:
        s = load_settings(cfg, ecfg["command_center"]["hub_dist"])
    except Exception:  # noqa: BLE001
        return False, "SMS alerts: the Command Center Twilio settings could not be read"
    have = {"sid": bool(s["sid"]), "token": bool(s["token"]), "from": bool(s["from"])}
    if not s["phones"]:
        return False, "SMS alerts: the Command Center notify list is empty"
    if not all(have.values()):
        return False, "SMS alerts: Twilio credentials are incomplete in the Command Center settings"
    return True, (f"SMS alerts ready: {len(s['phones'])} recipient(s) from the Command Center notify list "
                  f"({', '.join(mask_phone(p) for p in s['phones'])}), Twilio credentials present")


# ----------------------------------------------------------------------------- delivery
def _real_client(sid: str, token: str, timeout: float):
    from twilio.http.http_client import TwilioHttpClient
    from twilio.rest import Client
    return Client(sid, token, http_client=TwilioHttpClient(timeout=timeout))


def _client(sid: str, token: str, timeout: float):
    if CLIENT_FACTORY is not None:
        return CLIENT_FACTORY(sid, token, timeout)
    if _under_test() and not FORCE_REAL:
        raise RuntimeError("real SMS refused while tests are loaded")
    return _real_client(sid, token, timeout)


def deliver(body: str, sms_cfg: dict, hub_dist) -> dict:
    """Send `body` to every recipient. Never raises. -> {'sent': n, 'total': n, 'sids': [masked], 'phones': [masked], 'error': class|''}
    Runs in a daemon thread with a hard overall limit (max_total_seconds) so a dead network cannot hold the chain up."""
    res: dict = {"sent": 0, "total": 0, "sids": [], "phones": [], "error": ""}
    per_call = float(sms_cfg.get("timeout_seconds", 8))
    total_limit = float(sms_cfg.get("max_total_seconds", 20))

    def work():
        try:
            s = load_settings(sms_cfg, hub_dist)
            if not (s["phones"] and s["sid"] and s["token"] and s["from"]):
                res["error"] = "NotConfigured"
                return
            res["total"] = len(s["phones"])
            res["phones"] = [mask_phone(p) for p in s["phones"]]
            client = _client(s["sid"], s["token"], per_call)
            for p in s["phones"]:
                try:
                    m = client.messages.create(body=body, from_=s["from"], to=p)
                    res["sent"] += 1
                    res["sids"].append(mask_sid(getattr(m, "sid", "")))
                except Exception as exc:  # noqa: BLE001
                    res["error"] = type(exc).__name__
        except BaseException as exc:  # noqa: BLE001
            res["error"] = type(exc).__name__

    t = threading.Thread(target=work, daemon=True, name="sms-send")
    t.start()
    t.join(total_limit)
    if t.is_alive():
        res["error"] = res["error"] or "Timeout"
    return res


class SmsNotifier:
    """One per run. send() never raises and never blocks the chain for more than max_total_seconds."""

    def __init__(self, ecfg: dict, prof: dict, log, live: bool):
        self.cfg = ((prof.get("notify") or {}).get("sms") or {})
        self.hub = (ecfg.get("command_center") or {}).get("hub_dist", "")
        self.log, self.live = log, bool(live)
        self.enabled = bool(self.cfg.get("enabled"))
        self.keys: set = set()
        self.fails = 0
        self.prof = prof
        self.quiet = ecfg.get("sms_quiet_hours")

    def event_on(self, event: str) -> bool:
        return bool((self.cfg.get("events") or {}).get(event, True))

    def send(self, event: str, text: str, key: str | None = None) -> bool:
        try:
            if not self.enabled or not self.event_on(event):
                return False
            key = key or event
            if key in self.keys:
                return False
            self.keys.add(key)
            body = clean(_PCL.tagged(text) if _PCL else text)
            if not self.live:
                self.log.dry(f"WOULD TEXT [{event}]: {body}")
                return False
            if CLIENT_FACTORY is None and _under_test() and not FORCE_REAL:
                self.log.dry(f"WOULD TEXT [{event}] (test run - nothing sent): {body}")
                return False
            if in_quiet_hours(self.quiet):
                self.log.info(f"TEXT SKIPPED [{event}] - quiet hours {quiet_label(self.quiet)} (not held; emails still go out): {body}")
                return False
            if self.fails >= MAX_CONSECUTIVE_FAILURES:
                self.log.warn(FAIL_LINE)
                return False
            r = deliver(body, self.cfg, self.hub)
            if r["sent"] == 0:
                self.fails += 1
                self.log.warn(FAIL_LINE)
                return False
            self.fails = 0
            if r["sent"] < r["total"]:
                self.log.warn(FAIL_LINE + f" (for {r['total'] - r['sent']} of {r['total']} recipients)")
            self.log.ok(f"SMS sent [{event}] to {r['sent']} of {r['total']} recipient(s)")
            return True
        except BaseException:  # noqa: BLE001   (a text must never stop or crash the chain)
            try:
                self.log.warn(FAIL_LINE)
            except BaseException:  # noqa: BLE001
                pass
            return False

    # -- the chain's retry hook: the status's auto_resume events -> one text per automatic resume
    def retry_events(self, status) -> None:
        try:
            ar = (status.data.get("auto_resume") or {})
            used, mx = int(ar.get("used") or 0), int(ar.get("max") or 0)
            if used and any(e.get("kind") == "resume" for e in ar.get("events") or []):
                wait = (self.prof.get("auto_resume") or {}).get("wait_minutes", 20)
                self.send("retry_wait", f"PC2 weekend: a refresh failed before pasting anything. Automatic retry {used} of {mx} "
                                        f"in {float(wait):g} min. Nothing was pasted.", key=f"retry_wait:{used}")
        except BaseException:  # noqa: BLE001
            pass


# ----------------------------------------------------------------------------- message builders (short, no card data)
def _n(v) -> str:
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return str(v)


def counters_text(counters) -> str:
    if not isinstance(counters, dict):
        return ""
    parts = [f"{str(k)[:18]} {_n(v)}" for k, v in counters.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return ", ".join(parts[:6])


def msg_started(day: str) -> str:
    return f"PC2 weekend chain STARTED {day}. Refresh, PrivateCompany2 Collection Cron, refresh, Auth Cron."


def msg_refresh_done(n: int, total: int, label: str) -> str:
    return f"PC2 weekend: refresh {n} of {total} done (before {label})."


def msg_bot_started(label: str, rows) -> str:
    return f"PC2 weekend: {label} STARTING with {_n(rows)} loans."


def msg_bot_finished(label: str, rows, elapsed: str, counters) -> str:
    c = counters_text(counters)
    return f"PC2 weekend: {label} FINISHED in {elapsed}. {_n(rows)} loans." + (f" {c}" if c else "")


def msg_finished(elapsed: str, rows_by_label: list, resumes: int = 0) -> str:
    rows = "; ".join(f"{lab} {_n(r)}" for lab, r in rows_by_label if r is not None)
    return (f"PC2 weekend chain FINISHED OK in {elapsed}." + (f" {rows}." if rows else "") + (f" ({resumes} auto retry)" if resumes else ""))


def msg_bot_incomplete(label: str, inc: dict, elapsed: str) -> str:
    """A bot finished (ok) but rows were never attempted (alert-only bot: the chain continues and ends as INCOMPLETE)."""
    return (f"PC2 weekend: {label} finished in {elapsed} but INCOMPLETE: {_n(inc.get('never'))} of {_n(inc.get('total'))} rows never attempted. "
            f"NOT a pass.")


def msg_stopped(kind: str, step: str, reason: str) -> str:
    if kind == "INCOMPLETE":
        return f"PC2 weekend chain INCOMPLETE: {reason}"
    word = {"STOPPED": "STOPPED from the panel", "INTERRUPTED": "INTERRUPTED", "CRASHED": "CRASHED"}.get(kind, "FAILED")
    return f"PC2 weekend chain {word} at {step}. {reason}"


def msg_interference(bots: str, found: str) -> str:
    return (f"PC2 weekend WATCHDOG: another Command Center bot / chromedriver is running while {bots} works ({found}). When it finishes it can "
            f"close the chain bot's Chrome windows (10/17 Auth Cron). Nothing was touched - leave it alone or finish it.")


def msg_watchdog(kind: str, reason: str) -> str:
    return f"PC2 weekend WATCHDOG: run {kind}. {reason}"


# ----------------------------------------------------------------------------- one-time confirmation text (CLI)
def send_confirmation(ecfg: dict, prof: dict, state_dir: Path, now: datetime | None = None) -> dict:
    """Sends CONFIRM_TEXT once to every recipient. A second call refuses. Records a masked result in state_dir\\sms_confirm.json."""
    rec_path = Path(state_dir) / "sms_confirm.json"
    cfg = ((prof.get("notify") or {}).get("sms") or {})
    if rec_path.exists():
        try:
            prev = json.loads(rec_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            prev = {}
        if prev.get("ok"):
            return {"skipped": True, "reason": "already sent", **prev}
    r = deliver(CONFIRM_TEXT, cfg, ecfg["command_center"]["hub_dist"])
    rec = {"at": f"{(now or datetime.now()):%Y-%m-%d %H:%M:%S}", "ok": r["sent"] > 0, "sent": r["sent"], "total": r["total"],
           "recipients": r["phones"], "sids": r["sids"], "error": r["error"]}
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    rec_path.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return rec


def main(argv=None) -> int:
    global FORCE_REAL
    import argparse
    ap = argparse.ArgumentParser(description="Weekend chain SMS: --check (read-only) or --confirm (one text to every recipient)")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    import chain as C
    cfg = C.load_config()
    prof = cfg["profiles"]["weekend"]
    if a.check or not a.confirm:
        ok, line = check(cfg, prof)
        print(("OK  " if ok else "NOT READY  ") + line)
        return 0 if ok else 1
    FORCE_REAL = True
    ok, line = check(cfg, prof)
    print(line)
    if not ok:
        print("Not sending: settings are not ready.")
        return 1
    r = send_confirmation(cfg, prof, C.STATE_DIR)
    if r.get("skipped"):
        print(f"Not sent again: the confirmation text was already sent at {r.get('at')} ({r.get('sent')}/{r.get('total')}).")
        return 0
    print(f"Confirmation text: {'SENT' if r['ok'] else 'FAILED'} - {r['sent']} of {r['total']} recipient(s) "
          f"{r['recipients']}; message ids {r['sids']}" + (f"; error class {r['error']}" if r["error"] else ""))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())