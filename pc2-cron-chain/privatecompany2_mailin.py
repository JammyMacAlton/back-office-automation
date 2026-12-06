"""E2 "PrivateCompany2 Mail-In" (2026-10-26, Owner) - pure logic, no Excel / Chrome / network / email.

Owner: "based on the auth cron that we run, it doesn't matter the status because all of that is filtered by the initial auth
cron ... you will have to see what got declined in PrivateCompany2 for how much, then the Loan id and amount to apply using the PrivateCompany2 loan
mod bot - with the correct information in it". "it's not possible to apply a loan mod to an account with no payment history".
"if there are crazy weird scenarios skip it for now and report it".

For every row today's Auth Cron bot marked 'processed' whose Loan Id was 'declined' on today's PrivateCompany2 Collection Cron, the PrivateCompany2
amount (NOT the Auth amount, which is PrivateCompany2 + fee) is posted in PrivateCompany2 by the PrivateCompany2 Loan Mod bot as a mail-in payment.

Inputs (all files of ONE chain day, never globbed by "Auth*" - Auth Inhouse files are never read):
  * 'PrivateCompany2 Cron M.D_COMPLETE_COLLECTION.csv'  (worker_id, loan_id, amount, dealer, status, message, processed_at)
  * 'Auth Cron M.D_COMPLETE_AUTH.csv'         (quote_id, policy_no, amount, ..., status, ..., timestamp)
  * 'Auth Cron M.D_LOANIDS.csv'               (Loan Id, Quote ID, Policy No, Amount) = 'Auth Cron' sheet C:F side export
  * BOB '# of Customer's Approved Payments' per Loan Id (read from the Test PC2 BOB tab by the chain, or a BOB CSV in --replay)

decide_all() mirrors the 'PrivateCompany2 Mail-In' sheet formulas row for row (sheet_decision) and then adds the checks only Python makes
(final_decision): PrivateCompany2 and Auth times are today and the Auth capture came after the PrivateCompany2 decline, and the loan was not already
posted (ledger). The chain posts nothing unless the sheet and Python agree on every row and the whole-list limits hold.

CLI (read-only, writes only to --out):
  py -3 privatecompany2_mailin.py --replay "exports\\20261024_050501" --out "%TEMP%\\mailin_replay" [--loanids F] [--bob F] [--config config.json]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import socket
import sys
from datetime import date, datetime
from pathlib import Path

VERSION = "E2 2026-10-26"
ROOT = Path(__file__).resolve().parent

NONE = "NONE - no processed Auth Cron rows"
QUALIFIES = "QUALIFIES"
SKIP_NO_LOAN = "SKIP - no Loan Id for this Quote ID"
SKIP_QUOTE_MULTI = "SKIP - Quote ID on more than one Auth Cron row"
SKIP_AUTH_MULTI = "SKIP - Quote ID on more than one Auth Cron result row"
SKIP_NOT_ON_PRIVATECOMPANY2 = "SKIP - not on today's PrivateCompany2 Collection Cron"
SKIP_LOAN_MULTI = "SKIP - Loan Id on more than one PrivateCompany2 row"
SKIP_STATUS = "SKIP - PrivateCompany2 status {status} (not declined)"
SKIP_AMOUNT = "SKIP - Auth amount is not PrivateCompany2 amount + fee"
SKIP_NOT_IN_BOB = "SKIP - not in BOB (payment history unknown)"
SKIP_NO_HISTORY = "SKIP - no payment history"
SKIP_OVER_CAP = "SKIP - over PrivateCompany2 cap"
SKIP_ESCALATION = "SKIP - over escalation limit"
# Python-only checks (the sheet cannot see these)
SKIP_NOT_TODAY = "SKIP - PrivateCompany2 decline or Auth capture is not from the run day"
SKIP_TIME_ORDER = "SKIP - Auth capture is not after the PrivateCompany2 decline"
SKIP_TIME_UNKNOWN = "SKIP - PrivateCompany2 or Auth time unreadable"
SKIP_ALREADY_POSTED = "SKIP - already posted (ledger)"

# The fee and the cap limited prices below are private values; production reads them from the chain config.
# 0 in this public copy fails closed: the fee check never matches and every list is over its limits, so nothing is posted.
DEFAULTS = {"mode": "practice", "bot": "privatecompany2-loan-mod", "sheet": "PrivateCompany2 Mail-In", "history_sheet": "PrivateCompany2 Mail-In History",
            "auth_fee": 0.0, "escalation_limit": 0.0, "privatecompany2_cap": 0.0, "max_rows": 25, "max_total_amount": 0.0,
            "max_paste_rows": 5000, "require_sheet_python_agree": True, "require_auth_after_decline": True,
            "ledger_path": "state\\privatecompany2_mailin_ledger.csv", "write_timeout_minutes": 10, "csv_name": "PrivateCompany2 MailIn {m}.{d}.csv",
            "bob_sheet_prefix": "BOB", "bob_loan_header": "Loan", "bob_approved_header": "# of Customer's Approved Payments"}

LEDGER_COLS = ["Run Id", "Date", "Mode", "Quote ID", "Loan Id", "PrivateCompany2 Amount", "Auth Amount", "Dealer", "Sheet Decision",
               "Python Decision", "Bot Status", "Bot Message", "Bot Time", "Posted (Y/N)", "PC", "Chain build", "Loan Mod version",
               "Input SHA-256"]
APPLIED_STATUSES = {"success", "applied"}


def settings(cfg_block: dict | None) -> dict:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (cfg_block or {}).items() if not str(k).startswith("_")})
    return out


# ----------------------------------------------------------------------------------------------------------- small helpers
def norm_id(v) -> str:
    t = str(v if v is not None else "").strip()
    if t.endswith(".0") and t[:-2].isdigit():
        t = t[:-2]
    return t


def to_money(v) -> float | None:
    t = str(v if v is not None else "").replace(",", "").replace("$", "").strip()
    if not t:
        return None
    try:
        return round(float(t), 2)
    except ValueError:
        return None


def to_count(v) -> float | None:
    """BOB approved payments as a number, or None when it is not a number (the sheet's ISNUMBER)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip()
    if not re.fullmatch(r"-?\d+(\.\d+)?", t):
        return None
    return float(t)


def parse_privatecompany2_time(s: str) -> datetime | None:
    t = str(s or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    return None


def parse_auth_time(s: str) -> datetime | None:
    t = str(s or "").strip()
    for fmt in ("%m-%d-%y %H:%M", "%m-%d-%y %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%m/%d/%Y %H:%M"):
        try:
            return datetime.strptime(t, fmt)
        except ValueError:
            continue
    return None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _rows(path: Path) -> list[dict]:
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        return [{(k or "").strip(): (v or "") for k, v in r.items()} for r in csv.DictReader(fh)]


def _pick(row: dict, *names: str) -> str:
    low = {k.strip().lower(): v for k, v in row.items()}
    for n in names:
        if n.lower() in low:
            return str(low[n.lower()] or "").strip()
    return ""


# ----------------------------------------------------------------------------------------------------------- readers
def read_privatecompany2_complete(path: Path) -> list[dict]:
    out = []
    for r in _rows(path):
        out.append({"loan_id": norm_id(_pick(r, "loan_id", "Loan Id")), "amount": to_money(_pick(r, "amount", "Amount")),
                    "amount_text": _pick(r, "amount", "Amount"), "dealer": _pick(r, "dealer", "Dealer"),
                    "status": _pick(r, "status", "Status"), "time": _pick(r, "processed_at", "Time")})
    return out


def read_auth_complete(path: Path) -> list[dict]:
    if "inhouse" in Path(path).name.lower():
        raise ValueError(f"{Path(path).name} is an Auth Inhouse file - E2 reads Auth Cron only")
    out = []
    for r in _rows(path):
        out.append({"quote_id": norm_id(_pick(r, "quote_id", "Quote ID")), "amount": to_money(_pick(r, "amount", "Amount")),
                    "amount_text": _pick(r, "amount", "Amount"), "status": _pick(r, "status", "Status"),
                    "time": _pick(r, "timestamp", "Time")})
    return out


def read_loanids(path: Path) -> list[dict]:
    if "inhouse" in Path(path).name.lower():
        raise ValueError(f"{Path(path).name} is an Auth Inhouse file - E2 reads Auth Cron only")
    out = []
    for r in _rows(path):
        out.append({"loan_id": norm_id(_pick(r, "Loan Id", "loan_id")), "quote_id": norm_id(_pick(r, "Quote ID", "quote_id")),
                    "policy_no": _pick(r, "Policy No", "policy_no"), "amount": to_money(_pick(r, "Amount", "amount")),
                    "amount_text": _pick(r, "Amount", "amount")})
    return out


def read_bob_csv(path: Path, want: set[str] | None = None, loan_header: str = "Loan",
                 approved_header: str = "# of Customer's Approved Payments") -> dict[str, float | None]:
    """{loan_id: approved payments (None = not a number)} - only the two columns are kept (no other BOB data)."""
    out: dict[str, float | None] = {}
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        rd = csv.reader(fh)
        head = [h.strip().lower() for h in next(rd, [])]
        li, ai = head.index(loan_header.lower()), head.index(approved_header.lower())
        for row in rd:
            if len(row) <= max(li, ai):
                continue
            k = norm_id(row[li])
            if not k or (want is not None and k not in want) or k in out:
                continue
            out[k] = to_count(row[ai])
    return out


def read_ledger(path: Path) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    return _rows(p)


def append_ledger(path: Path, rows: list[dict]) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.is_file() or p.stat().st_size == 0
    with p.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=LEDGER_COLS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in LEDGER_COLS})
    return len(rows)


def needs_person(ledger: list[dict], day: str | None = None) -> list[dict]:
    """2026-10-27 (Owner approved idea 6; loan <LOAN_ID>): LIVE rows that qualified but were NOT posted, with no later 'Y' row for
    the same Loan Id on the same day (a hand post is recorded with mark_manual_post). day = 'YYYY-MM-DD' or None for every day."""
    posted = {(norm_id(r.get("Loan Id")), str(r.get("Date", ""))) for r in ledger
              if str(r.get("Posted (Y/N)", "")).strip().upper() == "Y"}
    out, seen = [], set()
    for r in ledger:
        if day and str(r.get("Date", "")) != day:
            continue
        if str(r.get("Mode", "")).upper() != "LIVE" or str(r.get("Posted (Y/N)", "")).strip().upper() == "Y":
            continue
        if "QUALIF" not in str(r.get("Python Decision", "")).upper():
            continue
        key = (norm_id(r.get("Loan Id")), str(r.get("Date", "")))
        if key in posted or key in seen:
            continue
        seen.add(key)
        out.append({"loan_id": key[0], "date": key[1], "quote_id": norm_id(r.get("Quote ID")), "amount": r.get("PrivateCompany2 Amount"),
                    "dealer": r.get("Dealer"), "run_id": r.get("Run Id"), "bot_status": r.get("Bot Status"),
                    "bot_message": str(r.get("Bot Message") or "").splitlines()[0][:160] if r.get("Bot Message") else ""})
    return out


def mark_manual_post(path: Path, loan_id: str, by: str, note: str = "", day: str | None = None,
                     now: datetime | None = None) -> dict:
    """Record that a person posted a not-posted loan by hand: appends a copy of that day's 'N' row with Mode MANUAL and
    Posted Y, so the chain (already_posted) never posts it again and it leaves the needs-a-person list. Add-only: no row is
    changed or removed. Refuses when the loan is not on the needs-a-person list for that day."""
    now = now or datetime.now()
    day = day or now.date().isoformat()
    loan = norm_id(loan_id)
    ledger = read_ledger(path)
    if not any(x["loan_id"] == loan for x in needs_person(ledger, day)):
        raise ValueError(f"Loan Id {loan} is not on the needs-a-person list for {day} (already posted, or never qualified)")
    src = [r for r in ledger if norm_id(r.get("Loan Id")) == loan and str(r.get("Date", "")) == day][-1]
    row = dict(src)
    row.update({"Mode": "MANUAL", "Posted (Y/N)": "Y", "Bot Status": "posted by hand",
                "Bot Message": f"posted by hand by {by}" + (f": {note}" if note else ""), "Bot Time": now.isoformat(timespec="seconds"),
                "PC": os.environ.get("COMPUTERNAME", "")})
    append_ledger(path, [row])
    return row


def already_posted(ledger: list[dict], loan_id: str, quote_id: str, auth_day: str, amount: float | None, day: str) -> str:
    """'' or why this loan counts as already posted. Only LIVE rows the bot applied (Posted Y) count; practice rows never do."""
    for r in ledger:
        if str(r.get("Posted (Y/N)", "")).strip().upper() != "Y":
            continue
        if norm_id(r.get("Loan Id")) == loan_id and str(r.get("Date", "")) == day:
            return f"posted today for Loan Id {loan_id} (run {r.get('Run Id')})"
        if (norm_id(r.get("Quote ID")) == quote_id and str(r.get("Date", "")) == auth_day
                and to_money(r.get("PrivateCompany2 Amount")) == amount):
            return f"posted for Quote ID {quote_id} on {auth_day} (run {r.get('Run Id')})"
    return ""


# ----------------------------------------------------------------------------------------------------------- the decision
def sheet_rule(c: dict, s: dict) -> str:
    """The 'PrivateCompany2 Mail-In' sheet's IFS (column AE), same order. c = one candidate with the lookups filled in."""
    if not c["loan_id"]:
        return SKIP_NO_LOAN
    if c["quote_rows"] > 1:
        return SKIP_QUOTE_MULTI
    if c["auth_rows"] > 1:
        return SKIP_AUTH_MULTI
    if c["privatecompany2_rows"] == 0:
        return SKIP_NOT_ON_PRIVATECOMPANY2
    if c["privatecompany2_rows"] > 1:
        return SKIP_LOAN_MULTI
    if str(c["privatecompany2_status"]).strip().lower() != "declined":
        return SKIP_STATUS.format(status=c["privatecompany2_status"])
    diff = (None if c["auth_amount"] is None or c["privatecompany2_amount"] is None else round(c["auth_amount"] - c["privatecompany2_amount"], 2))
    if diff is None or diff != round(float(s["auth_fee"]), 2):
        return SKIP_AMOUNT
    if c["approved"] is None:
        return SKIP_NOT_IN_BOB
    if c["approved"] < 1:
        return SKIP_NO_HISTORY
    if c["privatecompany2_amount"] > float(s["privatecompany2_cap"]):
        return SKIP_OVER_CAP
    if c["privatecompany2_amount"] > float(s["escalation_limit"]):
        return SKIP_ESCALATION
    return QUALIFIES


def decide_all(auth: list[dict], loanids: list[dict], privatecompany2: list[dict], bob: dict | None, s: dict,
               run_day: date, ledger: list[dict] | None = None) -> list[dict]:
    """One dict per Auth Cron 'processed' row (file order = the sheet's FILTER order). bob None = not read yet (approved=None)."""
    ledger = ledger or []
    q_rows: dict[str, list[dict]] = {}
    for r in loanids:
        q_rows.setdefault(r["quote_id"], []).append(r)
    a_count: dict[str, int] = {}
    for r in auth:
        a_count[r["quote_id"]] = a_count.get(r["quote_id"], 0) + 1
    a_first: dict[str, dict] = {}
    for r in auth:
        a_first.setdefault(r["quote_id"], r)
    l_rows: dict[str, list[dict]] = {}
    for r in privatecompany2:
        l_rows.setdefault(r["loan_id"], []).append(r)
    day = run_day.isoformat()
    out = []
    for a in auth:
        if str(a["status"]).strip().lower() != "processed":
            continue
        q = a["quote_id"]
        qr = q_rows.get(q) or []
        loan = qr[0]["loan_id"] if qr else ""
        lr = l_rows.get(loan) or [] if loan else []
        l0 = lr[0] if lr else {}
        first = a_first.get(q) or a
        c = {"quote_id": q, "loan_id": loan, "quote_rows": len(qr), "auth_rows": a_count.get(q, 0), "privatecompany2_rows": len(lr),
             "privatecompany2_amount": l0.get("amount"), "dealer": l0.get("dealer", ""), "privatecompany2_status": l0.get("status", "NOT ON PRIVATECOMPANY2 CRON") if lr else "NOT ON PRIVATECOMPANY2 CRON",
             "privatecompany2_time": l0.get("time", ""), "auth_amount": first.get("amount"), "auth_time": a.get("time", ""),
             "approved": (bob or {}).get(loan) if loan else None}
        c["sheet_decision"] = sheet_rule(c, s)
        final = c["sheet_decision"]
        if final == QUALIFIES:
            lt, at = parse_privatecompany2_time(c["privatecompany2_time"]), parse_auth_time(c["auth_time"])
            if lt is None or at is None:
                final = SKIP_TIME_UNKNOWN
            elif lt.date() != run_day or at.date() != run_day:
                final = SKIP_NOT_TODAY
            elif s.get("require_auth_after_decline", True) and not at > lt:
                final = SKIP_TIME_ORDER
            else:
                why = already_posted(ledger, loan, q, at.date().isoformat(), c["privatecompany2_amount"], day)
                if why:
                    final = SKIP_ALREADY_POSTED
                    c["ledger_note"] = why
        c["final_decision"] = final
        out.append(c)
    return out


def qualifying(rows: list[dict], key: str = "final_decision") -> list[dict]:
    return [r for r in rows if r.get(key) == QUALIFIES]


def bot_input_rows(rows: list[dict], key: str = "final_decision") -> list[tuple[str, str, str]]:
    return [(r["loan_id"], f"{r['privatecompany2_amount']:.2f}", r["dealer"]) for r in qualifying(rows, key)]


def write_bot_csv(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["Loan Id", "Amount", "Dealer"])
        w.writerows(rows)
    return p


def sanity_problems(rows: list[dict], s: dict) -> list[str]:
    """WHOLE LIST limits (any one = post nothing + alert)."""
    q = qualifying(rows)
    probs = []
    if len(q) > int(s["max_rows"]):
        probs.append(f"{len(q)} loans qualify, more than max_rows {s['max_rows']}")
    total = round(sum(r["privatecompany2_amount"] for r in q), 2)
    if total > float(s["max_total_amount"]):
        probs.append(f"total ${total:,.2f} is more than max_total_amount ${float(s['max_total_amount']):,.2f}")
    loans = [r["loan_id"] for r in q]
    if len(set(loans)) != len(loans):
        probs.append("the same Loan Id qualifies more than once")
    return probs


def _num_eq(a, b) -> bool:
    try:
        return round(float(a), 2) == round(float(b), 2)
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()


def compare_with_sheet(rows: list[dict], sheet_rows: list[dict], sheet_bot: list[list]) -> list[str]:
    """Row-for-row: Quote ID, Loan Id and decision (+ amount on QUALIFIES) of the sheet's decision block U:AE vs Python's
    sheet_decision, and the sheet's bot input A:C vs Python's sheet-qualifying list. [] = they agree."""
    diffs = []
    srows = [r for r in sheet_rows if str(r.get("decision", "")).strip() != NONE]
    if len(srows) != len(rows):
        diffs.append(f"sheet has {len(srows)} candidate row(s), Python {len(rows)}")
    for i, (p, sr) in enumerate(zip(rows, srows), start=2):
        sq, sl, sd = norm_id(sr.get("quote_id")), norm_id(sr.get("loan_id")), str(sr.get("decision", "")).strip()
        pl = p["loan_id"] or "NO LOAN ID"
        if sq != p["quote_id"] or (sl != pl) or sd != p["sheet_decision"]:
            diffs.append(f"row {i}: sheet {sq}/{sl}/{sd!r} vs Python {p['quote_id']}/{pl}/{p['sheet_decision']!r}")
        elif sd == QUALIFIES and not _num_eq(sr.get("amount"), p["privatecompany2_amount"]):
            diffs.append(f"row {i}: sheet amount {sr.get('amount')} vs Python {p['privatecompany2_amount']}")
    want = bot_input_rows(rows, "sheet_decision")
    got = [(norm_id(r[0]), r[1], str(r[2]).strip()) for r in sheet_bot if r and norm_id(r[0])]
    if len(got) != len(want):
        diffs.append(f"sheet bot input has {len(got)} row(s), Python {len(want)}")
    else:
        for (gl, ga, gd), (wl, wa, wd) in zip(got, want):
            if gl != wl or not _num_eq(ga, wa) or gd != wd:
                diffs.append(f"sheet bot input {gl},{ga},{gd} vs Python {wl},{wa},{wd}")
    return diffs


def ledger_rows(rows: list[dict], run_id: str, mode: str, run_day: date, chain_build: str, loanmod_version: str,
                input_sha: str, bot_results: dict | None = None) -> list[dict]:
    out = []
    for r in rows:
        b = (bot_results or {}).get(r["loan_id"]) if r.get("final_decision") == QUALIFIES else None
        posted = "Y" if (mode == "LIVE" and b and str(b.get("status", "")).lower() in APPLIED_STATUSES) else "N"
        out.append({"Run Id": run_id, "Date": run_day.isoformat(), "Mode": mode, "Quote ID": r["quote_id"], "Loan Id": r["loan_id"],
                    "PrivateCompany2 Amount": "" if r["privatecompany2_amount"] is None else f"{r['privatecompany2_amount']:.2f}",
                    "Auth Amount": "" if r["auth_amount"] is None else f"{r['auth_amount']:.2f}", "Dealer": r.get("dealer", ""),
                    "Sheet Decision": r.get("sheet_seen", r["sheet_decision"]), "Python Decision": r["final_decision"],
                    "Bot Status": (b or {}).get("status", "WOULD POST" if mode == "PRACTICE" and r["final_decision"] == QUALIFIES else ""),
                    "Bot Message": (b or {}).get("message", ""), "Bot Time": (b or {}).get("processed_at", ""), "Posted (Y/N)": posted,
                    "PC": socket.gethostname(), "Chain build": chain_build, "Loan Mod version": loanmod_version, "Input SHA-256": input_sha})
    return out


def summary(rows: list[dict]) -> dict:
    q = qualifying(rows)
    skips: dict[str, list[str]] = {}
    for r in rows:
        if r["final_decision"] != QUALIFIES:
            amt = "" if r["privatecompany2_amount"] is None else f"{r['privatecompany2_amount']:.2f}"
            skips.setdefault(r["final_decision"], []).append(f"{r['quote_id']}/{r['loan_id'] or '-'}/{amt or '-'}")
    return {"candidates": len(rows), "qualify": len(q), "total": round(sum(r["privatecompany2_amount"] for r in q), 2),
            "would_post": [f"{r['loan_id']} {r['privatecompany2_amount']:.2f} {r['dealer']} (Quote {r['quote_id']})" for r in q], "skips": skips}


def would_post_text(rows: list[dict], run_id: str, mode: str, sources: dict) -> str:
    sm = summary(rows)
    lines = [f"PRIVATECOMPANY2 MAIL-IN (E2) - {mode} - run {run_id} - {datetime.now():%m/%d/%Y %I:%M %p} CT",
             f"Candidates (Auth Cron processed): {sm['candidates']}   Qualify: {sm['qualify']}   Total ${sm['total']:,.2f}", ""]
    lines.append("WOULD POST (Loan Id, PrivateCompany2 amount, Dealer):" if mode != "LIVE" else "POST LIST (Loan Id, PrivateCompany2 amount, Dealer):")
    lines += [f"  {x}" for x in sm["would_post"]] or ["  (none)"]
    for why, items in sm["skips"].items():
        lines += ["", f"{why}: {len(items)}"] + [f"  {x}" for x in items]
    lines += ["", "Sources:"] + [f"  {k}: {v}" for k, v in sources.items()]
    return "\n".join(lines) + "\n"


def write_decisions(path: Path, rows: list[dict]) -> Path:
    cols = ["quote_id", "loan_id", "quote_rows", "auth_rows", "privatecompany2_rows", "privatecompany2_amount", "dealer", "privatecompany2_status", "privatecompany2_time",
            "auth_amount", "auth_time", "approved", "sheet_decision", "final_decision", "ledger_note"]
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return Path(path)


# ----------------------------------------------------------------------------------------------------------- offline replay
def _run_day_from_dir(run_dir: Path) -> date:
    m = re.match(r"(\d{8})_", Path(run_dir).name)
    if not m:
        raise ValueError(f"cannot read the run day from {run_dir.name} (expected YYYYMMDD_HHMMSS)")
    return datetime.strptime(m.group(1), "%Y%m%d").date()


def replay(run_dir: Path, out_dir: Path, loanids: Path | None = None, bob: Path | None = None, cfg_path: Path | None = None) -> dict:
    """Read-only replay of one chain run folder. Writes ONLY into out_dir. Never touches Excel, PrivateCompany2 or the ledger."""
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    if out_dir.resolve() == run_dir.resolve() or str(out_dir.resolve()).startswith(str(run_dir.resolve())):
        raise ValueError("--out must not be inside the run folder (replay never writes there)")
    day = _run_day_from_dir(run_dir)
    md = f"{day.month}.{day.day}"
    cfg = {}
    if cfg_path and Path(cfg_path).is_file():
        cfg = ((json.loads(Path(cfg_path).read_text(encoding="utf-8")).get("main_chain") or {}).get("privatecompany2_mailin")) or {}
    s = settings(cfg)
    src = {"privatecompany2_complete": run_dir / f"PrivateCompany2 Cron {md}_COMPLETE_COLLECTION.csv",
           "auth_complete": run_dir / f"Auth Cron {md}_COMPLETE_AUTH.csv",
           "loanids": Path(loanids) if loanids else run_dir / f"Auth Cron {md}_LOANIDS.csv"}
    for k, p in src.items():
        if not p.is_file():
            raise FileNotFoundError(f"{k}: {p} not found")
    privatecompany2, auth, lids = read_privatecompany2_complete(src["privatecompany2_complete"]), read_auth_complete(src["auth_complete"]), read_loanids(src["loanids"])
    want = {r["loan_id"] for r in lids}
    bobd = read_bob_csv(Path(bob), want, s["bob_loan_header"], s["bob_approved_header"]) if bob else {}
    if bob:
        src["bob"] = Path(bob)
    rows = decide_all(auth, lids, privatecompany2, bobd, s, day, ledger=[])
    out_dir.mkdir(parents=True, exist_ok=True)
    write_decisions(out_dir / "decisions_python.csv", rows)
    bot_csv = write_bot_csv(out_dir / s["csv_name"].format(m=day.month, d=day.day, y=day.year), bot_input_rows(rows))
    sources = {k: f"{v}  SHA-256 {sha256(v)[:16]}..." for k, v in src.items()}
    (out_dir / "WOULD_POST.txt").write_text(would_post_text(rows, f"replay {run_dir.name}", "REPLAY", sources), encoding="utf-8")
    sm = summary(rows)
    rec = {"replay_of": str(run_dir), "run_day": day.isoformat(), "built": VERSION, "pc": socket.gethostname(),
           "sources": {k: str(v) for k, v in src.items()}, "privatecompany2_rows": len(privatecompany2), "auth_rows": len(auth),
           "auth_processed": sum(1 for a in auth if a["status"].lower() == "processed"), "loanid_rows": len(lids),
           "bot_csv": str(bot_csv), "bot_csv_sha256": sha256(bot_csv), "sanity_problems": sanity_problems(rows, s), **sm}
    (out_dir / "run_record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="E2 PrivateCompany2 Mail-In - offline replay (read-only)")
    ap.add_argument("--replay", required=True, help="a chain run folder, e.g. exports\\20261024_050501")
    ap.add_argument("--out", required=True, help="output folder (must be outside the run folder)")
    ap.add_argument("--loanids", help="Quote ID -> Loan Id CSV (Loan Id, Quote ID, Policy No, Amount) if the run has no _LOANIDS.csv")
    ap.add_argument("--bob", help="BOB CSV (Loan, # of Customer's Approved Payments) for the approved-payments check")
    ap.add_argument("--config", default=str(ROOT / "config.json"))
    a = ap.parse_args(argv)
    rec = replay(Path(a.replay), Path(a.out), Path(a.loanids) if a.loanids else None, Path(a.bob) if a.bob else None, Path(a.config))
    print(f"REPLAY {rec['replay_of']} (run day {rec['run_day']}): PrivateCompany2 COMPLETE {rec['privatecompany2_rows']} rows, Auth Cron COMPLETE "
          f"{rec['auth_rows']} rows ({rec['auth_processed']} processed), Loan Id map {rec['loanid_rows']} rows")
    print(f"Candidates {rec['candidates']}  Qualify {rec['qualify']}  Total ${rec['total']:,.2f}")
    for x in rec["would_post"]:
        print(f"  WOULD POST {x}")
    for why, items in rec["skips"].items():
        print(f"  {why}: {', '.join(items)}")
    if rec["sanity_problems"]:
        print("  WHOLE-LIST LIMITS: " + "; ".join(rec["sanity_problems"]))
    print(f"Bot input: {rec['bot_csv']} (SHA-256 {rec['bot_csv_sha256'][:16]}...)  Files in {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
