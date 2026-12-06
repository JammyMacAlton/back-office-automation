"""2026-11-10 Owner: "can we make it so that we can toggle who gets the dialer email in that screen ... right now its sending out
to the entire list, but I just want to test email send it".

Switches for every dialer email, all under config.json dialer_email: recipients_off (UNTICKED), extra_to / extra_cc (panel Add),
removed (panel Remove).
  * missing / empty = everybody gets it (the behaviour before 11/10 - nothing changes until you untick someone and press Save)
  * it is read by chain.py for the dialer emails (the panel's dialer buttons, config key dialer_email)
  * if every To person is unticked, the first ticked CC person moves up to To (an email always has a To)
Panel: More > Dialers > "Dialer email: who gets it..." - a tick box + Remove per person, Add email (To/CC), Save, and Test send.
Test send = the latest filtered dialer CSV (the file the chain emailed) to ONLY the ticked people, subject starts with
'[TEST]'. It never reruns the chain or any bot, never touches Excel / Chrome / PrivateCompany7, and does NOT save the ticks.
    py -3 dialer_recipients.py --to a@example.com [--cc b@example.com] [--csv PATH]   (prints a JSON receipt)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import socket
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DOMAIN = "@example.com"
NAMES = {"ops-agent@example.com": "Ops Agent", "ops-lead@example.com": "Ops Lead",
         "manager@example.com": "Manager", "owner@example.com": "Owner"}
CSV_RE = re.compile(r"^Dialer \d{1,2}\.\d{1,2}\.csv$", re.I)


def name_of(addr: str) -> str:
    return NAMES.get(str(addr).strip().lower(), str(addr).split("@")[0])


def pretty(addrs) -> str:
    """'Owner (owner@example.com), Ops Lead (...)'"""
    return ", ".join(f"{name_of(a)} ({a})" for a in addrs)


def _clean(xs) -> list[str]:
    return [str(a).strip() for a in (xs or []) if str(a).strip()]


def _addrs(xs) -> set[str]:
    return {a.lower() for a in _clean(xs)}


def base_roster(cfg: dict) -> list[dict]:
    """The people written in config.json by hand (before any panel Add / Remove): the dialer email's To then CC. Each once."""
    de = (cfg or {}).get("dialer_email") or {}
    out, seen = [], set()
    for role, xs in (("To", de.get("to")), ("CC", de.get("cc"))):
        for a in _clean(xs):
            if a.lower() not in seen:
                seen.add(a.lower())
                out.append({"addr": a, "name": name_of(a), "role": role, "added": False})
    return out


def roster(cfg: dict) -> list[dict]:
    """What the panel shows: the base people minus dialer_email.removed, plus dialer_email.extra_to / extra_cc (panel Add),
    each with on = not in recipients_off."""
    de = (cfg or {}).get("dialer_email") or {}
    off, removed = off_set(cfg), _addrs(de.get("removed"))
    out = [dict(p) for p in base_roster(cfg) if p["addr"].lower() not in removed]
    seen = {p["addr"].lower() for p in out}
    for role, xs in (("To", de.get("extra_to")), ("CC", de.get("extra_cc"))):
        for a in _clean(xs):
            if a.lower() not in seen and a.lower() not in removed:
                seen.add(a.lower())
                out.append({"addr": a, "name": name_of(a), "role": role, "added": True})
    for p in out:
        p["on"] = p["addr"].lower() not in off
    return out


def off_set(cfg: dict) -> set[str]:
    return _addrs(((cfg or {}).get("dialer_email") or {}).get("recipients_off"))


def merge(to, cc, de: dict) -> tuple[list[str], list[str]]:
    """Adds the panel's extra_to / extra_cc and drops dialer_email.removed (same as chain._dialer_recipients_merge)."""
    de = de or {}
    removed = _addrs(de.get("removed"))
    out_to, out_cc, seen = [], [], set()
    for dst, xs in ((out_to, list(_clean(to)) + _clean(de.get("extra_to"))), (out_cc, list(_clean(cc)) + _clean(de.get("extra_cc")))):
        for a in xs:
            if a.lower() not in seen and a.lower() not in removed:
                seen.add(a.lower())
                dst.append(a)
    return out_to, out_cc


def apply_off(to, cc, off) -> tuple[list[str], list[str], list[str]]:
    """(to, cc, removed). Unticked people are dropped; an empty To borrows the first remaining CC."""
    off = {str(a).strip().lower() for a in (off or []) if str(a).strip()}
    to, cc = _clean(to), _clean(cc)
    removed = [a for a in to + cc if a.lower() in off]
    to = [a for a in to if a.lower() not in off]
    cc = [a for a in cc if a.lower() not in off and a.lower() not in {t.lower() for t in to}]
    if not to and cc:
        to, cc = [cc[0]], cc[1:]
    return to, cc, removed


EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


def check_new(addr: str, people) -> str:
    """'' = OK to add; otherwise a plain-English reason."""
    a = str(addr or "").strip()
    if not a:
        return "Type an email address first."
    if not EMAIL_RE.match(a):
        return f"'{a}' doesn't look like an email address (example: name@example.com)."
    if not a.lower().endswith(DOMAIN):
        return f"Only company addresses ending in {DOMAIN} can get the dialer file."
    for p in people or []:
        if p["addr"].lower() == a.lower():
            return f"{p['name']} ({p['addr']}) is already on the list."
    return ""


def save_people(config_path: Path, state_dir: Path, people) -> dict:
    """Saves exactly what the panel shows. people = [{addr, role 'To'|'CC', on}]. Writes ONLY dialer_email.extra_to / extra_cc /
    removed / recipients_off (+ a note); backup of config.json in state\\ first. Returns the saved block fields."""
    config_path, state_dir = Path(config_path), Path(state_dir)
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    blk = cfg.get("dialer_email")
    if not isinstance(blk, dict):
        raise OSError("config.json has no dialer_email block")
    people = [dict(p, addr=str(p["addr"]).strip()) for p in (people or []) if str(p.get("addr") or "").strip()]
    if not people:
        raise ValueError("Keep at least one person on the list - the dialer email needs someone to go to.")
    if not any(p.get("on") for p in people):
        raise ValueError("Tick at least one person - the dialer email needs someone to go to.")
    for p in people:
        bad = check_new(p["addr"], [])
        if bad:
            raise ValueError(bad)
    base = {p["addr"].lower(): p for p in base_roster(cfg)}
    shown = {p["addr"].lower() for p in people}
    fields = {
        "extra_to": [p["addr"] for p in people if p["addr"].lower() not in base and p.get("role") == "To"],
        "extra_cc": [p["addr"] for p in people if p["addr"].lower() not in base and p.get("role") != "To"],
        "removed": [p["addr"] for k, p in base.items() if k not in shown],
        "recipients_off": sorted([p["addr"] for p in people if not p.get("on")], key=str.lower),
    }
    state_dir.mkdir(exist_ok=True)
    shutil.copy2(config_path, state_dir / f"config_before_recipients_{datetime.now():%Y%m%d_%H%M%S}.json")
    blk.update(fields)
    blk["_recipients_off_note"] = ("2026-11-10 Owner: panel More > Dialers > 'Dialer email: who gets it'. Used by the dialer emails "
                                   "(the dialer buttons): extra_to / extra_cc = "
                                   "people added in the panel, removed = people removed in the panel, recipients_off = UNTICKED "
                                   "(no email). All empty = the to/cc lists exactly as written. If no To is left the first CC "
                                   "becomes To; nobody left = nothing is sent. Saved " + datetime.now().strftime("%m/%d/%Y %I:%M %p") + ".")
    tmp = config_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, config_path)
    return fields


def save_off(config_path: Path, state_dir: Path, off) -> list[str]:
    """Ticks only (keeps the current Add / Remove). Returns the saved unticked list."""
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    offl = {str(a).strip().lower() for a in (off or []) if str(a).strip()}
    people = [dict(p, on=p["addr"].lower() not in offl) for p in roster(cfg)]
    return save_people(config_path, state_dir, people)["recipients_off"]

def csv_rows(path: Path) -> int:
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.reader(fh)
        next(rd, None)
        return sum(1 for r in rd if any(str(c).strip() for c in r))


def latest_dialer_csv(root: Path = ROOT) -> Path | None:
    """The newest filtered 'Dialer m.d.csv' (never _raw / _REJECTED): the email receipts' attachment + exports\\*\\*\\."""
    root = Path(root)
    found: list[Path] = []
    for r in (root / "state").glob("dialer_email_*.json"):
        try:
            p = Path(json.loads(r.read_text(encoding="utf-8")).get("attachment_path") or "")
        except (OSError, ValueError):
            continue
        if p.name and CSV_RE.match(p.name) and p.is_file():
            found.append(p)
    exp = root / "exports"
    if exp.is_dir():
        found += [p for p in exp.glob("*/*/Dialer *.csv") if CSV_RE.match(p.name) and p.is_file()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def test_text(csv_path: Path, rows: int, to, cc, now: datetime) -> tuple[str, str]:
    st = datetime.fromtimestamp(Path(csv_path).stat().st_mtime)
    subject = f"[TEST] Dialer upload {st:%m/%d/%Y} - {rows:,} rows (PC2 Cron Chain)"
    body = (f"TEST SEND - only {pretty(list(to) + list(cc or []))} got this email.\n\n"
            f"This is the latest dialer upload file from the Cron Chain, re-sent from the panel's Test send. "
            f"Nothing was rerun and nothing was uploaded to the dialer.\n\n"
            f"File: {Path(csv_path).name}  (written {st:%m/%d/%Y %I:%M %p})\n"
            f"Rows: {rows:,}\n"
            f"Sent: {now:%m/%d/%Y %I:%M %p} from {socket.gethostname()} by Bot_Report.\n")
    return subject, body


def test_send(cfg: dict, to, cc, csv_path: Path | None, deliver, state_dir: Path | None = None, now: datetime | None = None) -> dict:
    """Emails csv_path to exactly to + cc via deliver(cfg, prof, to, subject, body, attach, cc=cc). Never raises: returns a receipt
    with ok True/False and a plain-English 'message'."""
    now = now or datetime.now()
    to, cc = _clean(to), _clean(cc)
    cc = [a for a in cc if a.lower() not in {t.lower() for t in to}]
    if not to and cc:
        to, cc = [cc[0]], cc[1:]
    bad = [a for a in to + cc if not a.lower().endswith(DOMAIN)]
    if not to:
        return {"ok": False, "message": "Not sent: nobody is ticked - tick at least one person, then press Test send."}
    if bad:
        return {"ok": False, "message": f"Not sent: only {DOMAIN} addresses are allowed ({', '.join(bad)})."}
    p = Path(csv_path) if csv_path else latest_dialer_csv()
    if not p or not p.is_file():
        return {"ok": False, "message": "Not sent: no dialer file was found yet (the chain writes one each morning)."}
    rows = csv_rows(p)
    if rows <= 0:
        return {"ok": False, "message": f"Not sent: {p.name} has no data rows."}
    subject, body = test_text(p, rows, to, cc, now)
    prof = {"notify": dict(((cfg or {}).get("main_chain") or {}).get("notify") or {})}
    rec = {"to": to, "cc": cc, "subject": subject, "attachment": p.name, "attachment_path": str(p), "rows": rows,
           "sent_at": now.isoformat(timespec="seconds"), "sent_by_pc": socket.gethostname(), "test": True}
    try:
        rec.update(deliver(cfg, prof, to, subject, body, p, cc=cc))
    except Exception as exc:  # noqa: BLE001
        rec.update(ok=False, message=f"Not sent: the email server said {type(exc).__name__}: {str(exc)[:200]}")
        return rec
    acc = list(rec.get("accepted") or [])
    if acc:
        rec.update(ok=True, message=f"Test email sent to {pretty(acc)}. Nobody else got it.\n\nSubject: {subject}\nFile: {p.name} ({rows:,} rows)"
                   + (f"\n\nThe server refused: {', '.join(rec.get('refused') or [])}" if rec.get("refused") else ""))
    else:
        rec.update(ok=False, message=f"Not sent: the email server refused {', '.join(rec.get('refused') or to + cc)}.")
    if state_dir:
        try:
            Path(state_dir).mkdir(exist_ok=True)
            (Path(state_dir) / f"dialer_test_send_{now:%Y%m%d_%H%M%S}.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
        except OSError:
            pass
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Test send of the latest dialer file to the ticked people only")
    ap.add_argument("--to", default="")
    ap.add_argument("--cc", default="")
    ap.add_argument("--csv", default="")
    a = ap.parse_args(argv)
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    sys.path.insert(0, str(ROOT))
    import chain   # Bot_Report SMTP, the same sender as the chain's dialer emails
    rec = test_send(cfg, a.to.split(","), a.cc.split(","), Path(a.csv) if a.csv else None, chain._smtp_deliver, ROOT / "state")
    print(json.dumps(rec))
    return 0 if rec.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
