"""Clark Kent Analysis Mode findings — locked SAMPLE v6 (2026-09-04).

Single extension point for the Analysis Mode email and the Issues sheet.
Do not import payment_core. Reads COMPLETE CSV rows as dicts.

Locked for now:
  per-quote issues = invalid email, address wrong, first-pmt off by >= 2 days
  no customer name, skip JSON First Pmt blobs
  waived-down: a FULL waive, or a waive of 15% or more of the down payment, is an issue (v1.8.243, Owner 11/04 - under Pricing)
  First Pmt / Pay Date columns only when they are errors
  top summary = Total Sales / Qualified Sales / Manual Conversion Rate (Wrongly Sold M2M / qualified)
  issue types live in the attached CSV + Issues sheet, not the email body
  Missing Recap / Data Errors stay out until Owner teaches those checks

Other bots and command_center.email_report are untouched.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import smtplib
import socket
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from email.mime.application import MIMEApplication
from email.header import Header
from email.mime.base import MIMEBase
from email import encoders
from email.utils import formatdate, getaddresses, make_msgid
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path
from typing import Any

_BOT_ROOT = Path(__file__).resolve().parent
_HUB = _BOT_ROOT.parent.parent
if str(_HUB) not in sys.path:
    sys.path.insert(0, str(_HUB))
if str(_BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(_BOT_ROOT))

from checklist_components import (  # noqa: E402
    CHECKLIST_AGENT_TALLY_HEADERS,
    CHECKLIST_BY_KEY,
    CHECKLIST_COMPONENTS,
    CHECKLIST_EMAIL_COMPONENTS,
    CHECKLIST_KEYS,
    CHECKLIST_TABLE_HEADERS,
    TEAM_TABLE_COLUMNS,
    TEAM_TABLE_DESCRIPTIONS,
    TEAM_TABLE_GROUP_BY_HEADER,
    checklist_email_components,
    default_fix_for_keys,
    failed_component_keys,
    failed_component_titles,
)

BOT_NAME = "Remove Processed Payments Bot"
# Email / report header — bot card name stays Clark Kent in Command Center.
EMAIL_REPORT_TITLE = "SALES DATA INTEGRITY REPORT (S.D.I.R)"
# Subject line only (Owner 2026-10-27): 'SDIR' without dots so it's easy to search in Outlook.
EMAIL_SUBJECT_TITLE = "SALES DATA INTEGRITY REPORT (SDIR)"


def _email_subject(
    when: datetime, subject_prefix: str = "", *, policy_count: int | None = None
) -> str:
    stamp = when.strftime("%Y-%m-%d %I:%M %p").replace(" 0", " ")
    if policy_count is not None and policy_count >= 0:
        return (
            f"{subject_prefix}{EMAIL_SUBJECT_TITLE} - {policy_count:,} policies - {stamp}"
        )
    return f"{subject_prefix}{EMAIL_SUBJECT_TITLE} - {stamp}"


def _email_header_html(*, on_navy: bool = True) -> str:
    if on_navy:
        return (
            '<div style="font-size:1.1rem;font-weight:700;color:#ffffff;">'
            f"{escape(EMAIL_REPORT_TITLE)}</div>"
        )
    return (
        '<div style="font-size:1.1rem;font-weight:700;">'
        f"{escape(EMAIL_REPORT_TITLE)}</div>"
    )


def _email_plain_head() -> list[str]:
    return [EMAIL_REPORT_TITLE]
REPORT_XLSX = (
    Path.home()
    / "OneDrive - PrivateCompany"
    / "Desktop"
    / "Sales Analysis - Findings.xlsx"
)
TEAM_SHEET = "Team"
WEEK_STORE = _BOT_ROOT / "analysis_week_store.json"
TALLY_STORE = _BOT_ROOT / "analysis_tally_store.json"
WEEK_TZ = ZoneInfo("America/Chicago")

_NAVY = "#1e3a5f"
_LABEL = "#d1d5db"
_VALUE = "#ffffff"
_INK = "#111827"
# Single quotes only: this goes inside style="..." attributes (10/22 fix — double quotes broke it).
_FONT = "'Segoe UI',Arial,Helvetica,sans-serif"

# Analysis COMPLETE CSVs carry these; payment-run COMPLETEs do not.
_ANALYSIS_MARKERS = ("Email Check", "First Pmt Check", "Address Match")

FIRST_PMT_MIN_DAYS = 2  # off by 2+ days is an issue; 1-day drift is not
_ARROW_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{4})\s*(?:→|->|=>)\s*(\d{1,2}/\d{1,2}/\d{4})$"
)
_MONEY_RE = re.compile(r"[^0-9.\-]")
_BOOL_OK = {"true", "yes", "ok", "match", "matches", "n/a", ""}

ISSUES_COLUMNS = [
    "Quote ID",
    "Agent",
    "Second Agent",
    "Team Code",
    "Email",
    "Address",
    "Effective Date",
    "First Pmt",
    "Pay Date",
    "Odometer",
    "Vehicle Odometer",
    "Mileage Match",
    "Mileage Check",
    "Issues",
]

# Constant first column — always listed, even at 0. Owner's 2026-09-04 roster.
TEAM_CODES = [
    "VO3",
    "V07",
    "V08",
    "V09",
    "V010",
    "0S1",
    "RO1",
    "T01",
    "T02",
    "RO2",
    "RO4",
]
# Sales Log spellings that should land on a constant row.
TEAM_ALIASES = {
    "VO3": "VO3",
    "V07": "V07",
    "VO7": "V07",
    "V08": "V08",
    "VO8": "V08",
    "V09": "V09",
    "VO9": "V09",
    "V010": "V010",
    "VO10": "V010",
    "0S1": "0S1",
    "OS1": "0S1",
    "RO1": "RO1",
    "T01": "T01",
    "T02": "T02",
    "RO2": "RO2",
    "RO4": "RO4",
}

# Future summary columns (Owner will teach these — do not invent counts):
#   Missing Recap, Data Errors, Missing Recap %, Bad Data %
TOP_SUMMARY_LOCKED = ("Total Sales", "Qualified Sales", "Manual Conversion Rate")
QUALIFIED_SALES_HEADER = "Qualified Sales"

# Canonical issue tally — email headers, bump(), and tally sheets share this list.
# (email_header, count_label, stats_key)
ISSUE_TALLY_SPEC: list[tuple[str, str, str]] = [
    ("Invalid Email", "Invalid email", "invalid_email"),
    ("Address — double-check", "Address wrong", "address_wrong"),
    # stats key must differ from the checklist key "first_pmt" or each failure counts twice (fixed 10/22)
    ("First Pmt off", "First pmt 2+ days off", "first_pmt_off"),
    ("Fin Months", "Finance Months Incorrect", "finance_months"),
    ("Wrongly Sold M2M", "Product wrong", "product_wrong"),
    ("ACH Savings", "Wrong ACH", "wrong_ach"),
    ("ACH Checking, incomplete", "Incomplete ACH", "incomplete_ach"),
    ("Neither card nor ACH", "No payment method", "no_payment_method"),
    ("ACH Present, No card", "ACH overrode CC", "ach_overrode_cc"),
    ("Miss Recording", "Missing recording", "missing_recording"),
    ("Missing VIN", "Missing VIN", "missing_vin"),
    ("VIN Verify", "VIN Needs to Be Verified", "vin_needs_verified"),
    ("Mileage Check", "Mileage ends in zeroes", "mileage_zeroes"),
    ("Canceled", "Contract canceled", "contract_canceled"),
]
ISSUE_STAT_KEYS = {label: key for _, label, key in ISSUE_TALLY_SPEC}
DATA_PCT_HEADER = "Sales with data issues %"
CANCEL_PCT_HEADER = "Cancel %"
MISSING_RECORDING_KEY = "missing_recording"
CONTRACT_CANCELED_KEY = "contract_canceled"
CONTRACT_CANCELED_LABEL = "Contract canceled"
NOT_CHECKED_LAST_SCAN = "Not Checked last scan"
_CANCELED_STATUS_RE = re.compile(r"cancel", re.I)


def _issue_table_headers() -> tuple[str, ...]:
    headers: list[str] = []
    for header, _, _ in ISSUE_TALLY_SPEC:
        if header != "Canceled":
            headers.append(header)
        if header == "Miss Recording":
            headers.append(DATA_PCT_HEADER)
        if header == "Canceled":
            headers.append(CANCEL_PCT_HEADER)
    return tuple(headers)


EMAIL_TABLE_HEADERS = (
    "Team",
    "Agents",
    "Total Sales",
    QUALIFIED_SALES_HEADER,
    "Manual Conversion Rate",
) + _issue_table_headers()

FIX_NEEDED_BY_LABEL: dict[str, str] = {
    "Invalid email": "Correct customer email",
    "Address wrong": "Please double-check address (see Address Fix in Detail)",
    "First pmt 2+ days off": "Align First Payment Date",
    "Finance Months Incorrect": "Set Term to 36 or 48 to match Coverage",
    "Product wrong": "Convert VIN sale from PrivateCompany VSC M2M to PrivateCompany2 VSC (36/48 mo)",
    "Wrong ACH": "Change payment source from ACH Savings to Checking",
    "Incomplete ACH": "Complete ACH Checking — Transit #, Account #, and Bank Name required",
    "No payment method": "Add a payment method — no card and no ACH on file",
    "ACH overrode CC": "Add credit card on file — only ACH on payment methods",
    "Missing recording": "Verify call recording in PrivateCompany7",
    "Recording check unavailable": "Retry analysis — contact/recording check did not run",
    "Missing VIN": "Add VIN on vehicle record",
    "VIN Needs to Be Verified": "Verify VIN and clear Pending VIN status",
    "Mileage ends in zeroes": "Confirm odometer — mileage ends in three or more zeroes",
    "Autoplan 5 not eligible": (
        "Vehicle is over Autoplan 5 limits (275,000 miles / 25 model years) - review the plan"
    ),
    "Addon1 loan": "Remove loan ID — Addon1 is not financed",
    "Full down payment waived": "Entire down payment was waived — review the waiver",
    "Down payment waived 15% or more": "15% or more of the down payment was waived — review the waiver",
}


def _empty_stats() -> dict[str, Any]:
    stats: dict[str, Any] = {
        "sales": 0,
        "m2m": 0,
        "conversion_eligible": 0,
        "issues": 0,
        "waived": 0,
        "waived_total": 0.0,
        "data_issues": 0,
        "product_correct": 0,
        "agents": {},
    }
    for _, _, key in ISSUE_TALLY_SPEC:
        stats[key] = 0
    for key in CHECKLIST_KEYS:
        stats[key] = 0
    return stats


def _bump_checklist_components(stats: dict[str, Any], component_keys: list[str]) -> None:
    seen: set[str] = set()
    for key in component_keys:
        if key in seen:
            continue
        seen.add(key)
        stats[key] = int(stats.get(key) or 0) + 1


def _issues_pct(sales: int, stats: dict[str, Any]) -> str:
    issues = int(stats.get("issues") or 0)
    pct = round(100.0 * issues / sales) if sales else 0
    return f"{pct}%"


def _checklist_tally_dict(stats: dict[str, Any]) -> dict[str, Any]:
    sales = int(stats.get("sales") or 0)
    out: dict[str, Any] = {"Sales": sales}
    for header, key, _group in TEAM_TABLE_COLUMNS:
        out[header] = int(stats.get(key) or 0)
    return out


def fix_needed_for_checklist(row: dict[str, Any], labels: list[str]) -> str:
    """Checklist fix lines — row-specific when available, else desk-guide default."""
    keys = failed_component_keys(labels)
    specific = fix_needed_for_row(row, labels)
    if specific.strip():
        return specific
    return default_fix_for_keys(keys)


def fix_needed_for_labels(labels: list[str]) -> str:
    out: list[str] = []
    for label in labels:
        text = FIX_NEEDED_BY_LABEL.get(label)
        if text and text not in out:
            out.append(text)
    return "\n".join(out)


def _address_action_text(specific: str) -> str:
    text = str(specific or "").strip()
    if " — " in text:
        text = text.split(" — ", 1)[-1].strip()
    elif " - " in text and ("→" in text or "->" in text):
        _head, tail = text.split(" - ", 1)
        if "→" in tail or "->" in tail:
            text = tail.strip()
    return f"Please double-check address: {text}"


def _first_pmt_action_text(specific: str) -> str:
    match = _ARROW_RE.search(str(specific or "").strip())
    if match:
        return f"Update First Payment Date from {match.group(1)} to {match.group(2)}"
    return FIX_NEEDED_BY_LABEL.get("First pmt 2+ days off", "Align First Payment Date")


def _product_wrong_issue_text(row: dict[str, Any], product_check: str) -> str:
    low = product_check.lower()
    extras: list[str] = []
    coverage = _cell(row, "Coverage")
    product = _cell(row, "Product Name", "Product")
    if coverage and coverage.lower() not in low:
        extras.append(coverage)
    if product and product.lower() not in low:
        extras.append(product)
    if not extras:
        return product_check
    return f"{product_check} · {' · '.join(extras)}"


def _fix_line_for_label(row: dict[str, Any], label: str) -> str:
    action = FIX_NEEDED_BY_LABEL.get(label, "")
    if label == "First pmt 2+ days off":
        return _first_pmt_action_text(_cell(row, "First Pmt Check"))
    if label == "Address wrong":
        specific = _cell(row, "Address Fix")
        if specific:
            return _address_action_text(specific)
        return action
    if label == "VIN Needs to Be Verified":
        vin = _cell(row, "VIN", "VIN_Live")
        if vin:
            return f"Verify VIN {vin} and clear Pending VIN status"
        return action
    return action


def fix_needed_for_row(row: dict[str, Any], labels: list[str]) -> str:
    out: list[str] = []
    for label in labels:
        line = _fix_line_for_label(row, label)
        if line and line not in out:
            out.append(line)
    return "\n".join(out)


def csv_looks_like_analysis(headers: list[str] | None) -> bool:
    names = {str(h or "").strip() for h in (headers or [])}
    return sum(1 for m in _ANALYSIS_MARKERS if m in names) >= 2


def csv_file_is_analysis(csv_path: Path) -> bool:
    path = Path(csv_path)
    if not path.is_file():
        return False
    try:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            headers = next(reader, [])
    except OSError:
        return False
    return csv_looks_like_analysis(headers)



def canonical_team(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    return TEAM_ALIASES.get(text) or TEAM_ALIASES.get(text.upper()) or text


def load_manager_lookup(sales_log: Path | None = None) -> dict[str, dict[str, str]]:
    """Map Agent / Email / Agent Code -> Sales Rep Manager.

    Prefers the indexed master roster (agent_manager_index.json) sitting in
    the Clark Kent bot folder. Falls back to a Sales Log.csv if present.
    When sales_log is passed explicitly, use THAT file only (no master mix-in)
    so a single-day run stays locked to that day.
    """
    out: dict[str, dict[str, str]] = {"email": {}, "agent": {}, "code": {}, "agent_code": {}}
    # 2026-11-04 (Owner): the 9/4 agent_manager_index.json roster is no longer used (it was stale:
    # Richard P -> 4126/V07, newer agents blank). Team = Sales Rep Manager first; PrivateCompany7 is the fallback.
    _add_privatecompany7_agents(out)
    path = Path(sales_log) if sales_log else _BOT_ROOT / "Sales Log.csv"
    if path.is_file():
        with path.open(encoding="utf-8-sig", newline="", errors="replace") as fh:
            for row in csv.DictReader(fh):
                mgr = canonical_team(
                    row.get("SalesRepManager") or row.get("Sales Rep Manager") or ""
                )
                if not mgr:
                    continue
                email = str(row.get("Email") or "").strip().lower()
                agent = str(row.get("SalesRep") or row.get("AssignedTo") or row.get("Agent") or "").strip()
                code = str(row.get("AgentCode") or row.get("Agent Code") or "").strip()
                if email and email not in out["email"]:
                    out["email"][email] = mgr
                if agent and agent not in out["agent"]:
                    out["agent"][agent] = mgr
                if agent and code and agent not in out["agent_code"]:
                    out["agent_code"][agent] = code
                if code and code not in out["code"]:
                    out["code"][code] = mgr
    _add_day_sales_log(out)
    return out


# S.D.I.R sets this to the day's Master Sales Log slice so agent codes and teams
# come straight from each sale (QuoteId -> AgentCode / SalesRepManager).
SALES_LOG_ENV = "SDIR_SALES_LOG"
# PrivateCompany7 YCC agent list (#/agents): agent code (PrivateCompany7 Agent ID) -> PrivateCompany7 group. Used for the team ONLY when a
# sale has no Sales Rep Manager (Owner 11/04: "always use sales rep manager first ... the privatecompany7 list could have
# old stuff"). First file found: $SDIR_PRIVATECOMPANY7_AGENTS, <bot>/privatecompany7_agents.json, R.D.I.R data/privatecompany7_agents.json.
PRIVATECOMPANY7_AGENTS_ENV = "SDIR_PRIVATECOMPANY7_AGENTS"
PRIVATECOMPANY7_AGENTS_FILES = (
    _BOT_ROOT / "privatecompany7_agents.json",
    Path.home() / "OneDrive - PrivateCompany" / "Desktop" / "R.D.I.R" / "_engine" / "data" / "privatecompany7_agents.json",
)


def _add_privatecompany7_agents(out: dict[str, dict[str, str]], path: str | None = None) -> None:
    out.setdefault("privatecompany7_code", {})
    raw = path if path is not None else os.environ.get(PRIVATECOMPANY7_AGENTS_ENV, "")
    cands = [Path(raw)] if raw else list(PRIVATECOMPANY7_AGENTS_FILES)
    for p in cands:
        if not p.is_file():
            continue
        try:
            import json
            agents = json.loads(p.read_text(encoding="utf-8")).get("agents") or []
        except Exception:
            continue
        # active logins win when one code shows up twice
        for rec in sorted(agents, key=lambda a: str(a.get("active") or "") != "Y"):
            code = str(rec.get("agent_id") or "").strip()
            grp = canonical_team(rec.get("group") or "")
            if code and grp and code not in out["privatecompany7_code"]:
                out["privatecompany7_code"][code] = grp
        return


def _add_day_sales_log(out: dict[str, dict[str, str]], path: str | None = None) -> None:
    out.setdefault("quote_code", {})
    out.setdefault("quote_team", {})
    raw = path if path is not None else os.environ.get(SALES_LOG_ENV, "")
    log_path = Path(raw) if raw else None
    if not log_path or not log_path.is_file():
        return
    try:
        with log_path.open(encoding="utf-8-sig", newline="", errors="replace") as fh:
            for row in csv.DictReader(fh):
                qid = str(row.get("QuoteId") or row.get("Quote ID") or "").strip()
                if not qid:
                    continue
                code = str(row.get("AgentCode") or row.get("Agent Code") or "").strip()
                team = canonical_team(row.get("SalesRepManager") or row.get("Sales Rep Manager") or "")
                if code:
                    out["quote_code"][qid] = code
                if team:
                    out["quote_team"][qid] = team
    except OSError:
        pass


def agent_code_for_row(row: dict[str, Any], lookup: dict[str, dict[str, str]] | None) -> str:
    """Agent code for a sale (2026-11-04): the row's own AgentCode, then the day's sales log by Quote ID,
    then a Sales Log name match (Agent / AssignedTo), else '(no code)'."""
    lookup = lookup or {}
    code = _cell(row, "AgentCode", "Agent Code")
    qid = _cell(row, "Quote ID", "QuoteId")
    if not code and qid:
        code = (lookup.get("quote_code") or {}).get(qid) or ""
    if not code:
        code = (lookup.get("agent_code") or {}).get(_cell(row, "Agent", "AssignedTo"), "")
    return code or "(no code)"


def _is_correct_product(row: dict[str, Any], component_keys: list[str]) -> bool:
    """Every sale that is not Incorrect Product counts as Correct, so Correct + Incorrect = Total Sales.

    Includes non-vehicle plans (Home, Consumer Electronics, Autoplan 5, Addon1). 10/22 decision.
    """
    _ = row
    return "product" not in component_keys


def team_for_row(row: dict[str, Any], lookup: dict[str, dict[str, str]] | None) -> str:
    """Team (2026-11-04, Owner): Sales Rep Manager first - the row's own, then the day's sales log by
    Quote ID - then the agent code's PrivateCompany7 group, then a Sales Log name/email match."""
    direct = canonical_team(
        _cell(row, "SalesRepManager", "Sales Rep Manager", "Sales Rep Mgr", "Team Code")
    )
    if direct:
        return direct
    lookup = lookup or {}
    qid = _cell(row, "Quote ID", "QuoteId")
    if qid and (lookup.get("quote_team") or {}).get(qid):
        return lookup["quote_team"][qid]
    code = agent_code_for_row(row, lookup)
    if code and code != "(no code)" and (lookup.get("privatecompany7_code") or {}).get(code):
        return lookup["privatecompany7_code"][code]
    email = _cell(row, "Email").lower()
    if email and lookup.get("email", {}).get(email):
        return lookup["email"][email]
    agent = _cell(row, "Agent", "AssignedTo")
    if agent and lookup.get("agent", {}).get(agent):
        return lookup["agent"][agent]
    second = _cell(row, "Second Agent")
    if second and lookup.get("agent", {}).get(second):
        return lookup["agent"][second]
    return ""


def read_rows(csv_path: Path) -> tuple[list[dict[str, str]], list[str]]:
    path = Path(csv_path)
    if not path.is_file():
        return [], []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        headers = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]
        rows = [
            {k.strip(): ("" if v is None else str(v).strip()) for k, v in r.items() if k}
            for r in reader
        ]
    return rows, headers


def _run_day_ct(when: datetime) -> date:
    local = when if when.tzinfo else when.replace(tzinfo=WEEK_TZ)
    return local.astimezone(WEEK_TZ).date()


def _parse_effective_date(raw: str) -> date | None:
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def filter_rows_for_run_summary(
    rows: list[dict[str, Any]],
    when: datetime,
) -> list[dict[str, Any]]:
    """Keep rows whose Effective Date matches the run finish day (America/Chicago)."""
    run_day = _run_day_ct(when)
    return [
        row
        for row in rows
        if _parse_effective_date(_cell(row, "Effective Date")) == run_day
    ]


def _effective_dates_from_rows(rows: list[dict[str, Any]]) -> list[date]:
    dates: list[date] = []
    seen: set[date] = set()
    for row in rows:
        d = _parse_effective_date(_cell(row, "Effective Date"))
        if d and d not in seen:
            seen.add(d)
            dates.append(d)
    return sorted(dates)


def resolve_run_summary(
    rows: list[dict[str, Any]],
    when: datetime,
) -> tuple[dict[str, Any], str, str]:
    """Metrics + team/agent table use this COMPLETE file only — not a day slice or cumulative store.

    Title/subtitle come from Effective Dates in the file (e.g. 9.2–9.8).
    """
    summary_rows = list(rows)
    findings = collect_findings(summary_rows)
    dates = _effective_dates_from_rows(summary_rows)
    title = _run_summary_title(when, dates)
    subtitle = _run_summary_subtitle(when, findings, dates)
    return findings, title, subtitle


def _run_summary_title(when: datetime, effective_dates: list[date] | None = None) -> str:
    """Email metric block title, e.g. 9.8 Analysis or 9.2–9.8 Analysis."""
    dates = effective_dates or []
    if len(dates) == 1:
        d = dates[0]
        return f"{d.month}.{d.day} Analysis"
    if len(dates) > 1:
        lo, hi = dates[0], dates[-1]
        return f"{lo.month}.{lo.day}–{hi.month}.{hi.day} Analysis"
    d = _run_day_ct(when)
    return f"{d.month}.{d.day} Analysis"


def _run_summary_subtitle(
    when: datetime,
    run_findings: dict[str, Any],
    effective_dates: list[date] | None = None,
) -> str:
    scanned = int(run_findings.get("scanned") or 0)
    dates = effective_dates or []
    if len(dates) > 1:
        lo, hi = dates[0], dates[-1]
        return (
            f"Effective Dates {lo.month}/{lo.day}/{lo.year} – "
            f"{hi.month}/{hi.day}/{hi.year} · {scanned:,} policies"
        )
    if len(dates) == 1:
        d = dates[0]
        return f"Effective Date {d.month}/{d.day}/{d.year} · {scanned:,} policies"
    d = _run_day_ct(when)
    return f"Effective Date {d.month}/{d.day}/{d.year} · {scanned:,} policies"


def _cell(row: dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in row and row[key] is not None and str(row[key]).strip():
            return str(row[key]).strip()
    return ""


def _contract_status_text(row: dict[str, Any]) -> str:
    return _cell(row, "Contract Status", "ContractStatus_Live")


def _is_canceled_contract(row: dict[str, Any]) -> bool:
    text = _contract_status_text(row)
    return bool(text and _CANCELED_STATUS_RE.search(text))


def _bump_canceled_tally(stats: dict[str, Any]) -> None:
    stats[CONTRACT_CANCELED_KEY] = int(stats.get(CONTRACT_CANCELED_KEY) or 0) + 1


def _cancel_pct(sales: int, stats: dict[str, Any]) -> int:
    canceled = int(stats.get(CONTRACT_CANCELED_KEY) or 0)
    return round(100.0 * canceled / sales) if sales else 0


def _contract_status_checked(findings: dict[str, Any]) -> bool:
    if "contract_status_checked" not in findings:
        return True
    return bool(findings.get("contract_status_checked"))


def _cancel_pct_display(sales: int, stats: dict[str, Any], findings: dict[str, Any] | None = None) -> str:
    if findings is not None and not _contract_status_checked(findings):
        return NOT_CHECKED_LAST_SCAN
    return f"{_cancel_pct(sales, stats)}%"


def format_address(row: dict[str, Any]) -> str:
    street = _cell(row, "Address", "BillingStreet")
    apt = _cell(row, "Apt/Suite/Unit")
    city = _cell(row, "City", "BillingCity")
    state = _cell(row, "State", "BillingState")
    zip_code = _cell(row, "Customer Zip Code", "BillingPostalCode", "Zip")
    line = street
    if apt:
        line = f"{line}, {apt}" if line else apt
    city_state = " ".join(p for p in (city, state) if p)
    parts = [p for p in (line, city_state, zip_code) if p]
    return ", ".join(parts)


def _is_false(value: Any) -> bool:
    text = str(value or "").strip().lower()
    return text in ("false", "0", "no", "double check")


def _parse_money(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    cleaned = _MONEY_RE.sub("", text.replace(",", ""))
    try:
        return float(cleaned) if cleaned else 0.0
    except ValueError:
        return 0.0


def _vin_finding_for_row(row: dict[str, Any]) -> str:
    from source.ck_a_vin import (
        VIN_FINDING_MISSING,
        VIN_FINDING_NEEDS_VERIFIED,
        classify_vin_finding,
    )

    classified = classify_vin_finding(
        _cell(row, "VIN", "VIN_Live"),
        _cell(row, "Product Name", "Product_Live"),
        _cell(row, "Coverage", "Coverage_Live"),
        contract_status=_cell(row, "Contract Status", "ContractStatus_Live", "Contract Status Check"),
    )
    if classified:
        return classified
    vin_check = _cell(row, "VIN Check")
    if vin_check and "needs to be verified" in vin_check.lower():
        return VIN_FINDING_NEEDS_VERIFIED
    return ""


def _is_m2m(row: dict[str, Any]) -> bool:
    """Sold as M2M = PrivateCompany VSC M2M only (not Home/Critical/Consumer/Addon1 M2M)."""
    from source.ck_a_product import is_privatecompany_vsc_m2m_product

    product = _cell(row, "Product Name", "Product")
    return is_privatecompany_vsc_m2m_product(product)


def _is_conversion_eligible(row: dict[str, Any]) -> bool:
    """PrivateCompany2-qualified auto (VIN + PrivateCompany2 or PrivateCompany VSC M2M) plus home plans."""
    from source.ck_a_product import (
        is_auto_plan,
        is_privatecompany_vsc_m2m_product,
        is_home_plan,
        is_privatecompany2_vsc_product,
        vin_is_on_file,
    )

    product = _cell(row, "Product Name", "Product", "Product_Live")
    coverage = _cell(row, "Coverage", "Coverage_Live")
    if is_home_plan(product, coverage):
        return True
    if not is_auto_plan(product, coverage):
        return False
    if not vin_is_on_file(_cell(row, "VIN", "VIN_Live")):
        return False
    # v1.8.242 - a vehicle no PrivateCompany2 VSC can cover (high mileage / age) is not a missed conversion.
    if "not privatecompany2 vsc eligible; coverage plan correct" in _cell(row, "Product Check").lower():
        return False
    return is_privatecompany2_vsc_product(product) or is_privatecompany_vsc_m2m_product(product)


def _manual_conversion_pct(wrong: int, eligible: int) -> str:
    return f"{round(100.0 * wrong / eligible) if eligible else 0}%"


def first_pmt_error(raw: Any) -> str | None:
    """Return display text when First Pmt is off by >= 2 days. Skip JSON blobs."""
    value = str(raw or "").strip()
    if not value or value.startswith("{"):
        return None
    match = _ARROW_RE.match(value)
    if not match:
        return None
    try:
        d1 = datetime.strptime(match.group(1), "%m/%d/%Y")
        d2 = datetime.strptime(match.group(2), "%m/%d/%Y")
    except ValueError:
        return None
    delta = abs((d2 - d1).days)
    if delta < FIRST_PMT_MIN_DAYS:
        return None
    return f"{delta}d off: {value}"


def _recording_is_issue(recording_check: str) -> bool:
    """True when Recording Check is a problem (missing, no phone, PrivateCompany7 down, etc.)."""
    text = str(recording_check or "").strip()
    if not text:
        return False
    low = text.lower()
    if low.startswith("matched "):
        return False
    if low in _BOOL_OK:
        return False
    return True


def _issues_for_row(row: dict[str, Any]) -> tuple[list[str], list[str], str, str]:
    """Return (issue texts, count labels, first_pmt display, pay_date display).

    Add new Analysis Mode checks here. Waived-down counts only as a FULL waive or a waive of
    15% or more of the down payment (see _full_waive_issue); recap/data-errors stay out until they are taught.
    """
    issues: list[str] = []
    labels: list[str] = []

    email_check = _cell(row, "Email Check")
    if email_check and email_check.lower() not in _BOOL_OK:
        issues.append(email_check)
        labels.append("Invalid email")

    address_is_wrong = (
        row.get("Address Match") not in (None, "")
        and _is_false(row.get("Address Match"))
    )
    if address_is_wrong:
        issues.append("Address — please double-check")
        labels.append("Address wrong")
        address_fix = _cell(row, "Address Fix")
        if address_fix:
            issues.append("Address note: " + address_fix)

    fp_display = first_pmt_error(row.get("First Pmt Check"))
    pay_display = ""
    if fp_display:
        issues.append("First pmt " + fp_display)
        labels.append("First pmt 2+ days off")
        if _is_false(row.get("Payment Date")):
            pay_display = "False"
            issues.append("Payment Date mismatch")

    recording_check = _cell(row, "Recording Check")
    if _recording_is_issue(recording_check):
        rec_low = recording_check.lower()
        if (
            "privatecompany7 cache unavailable" in rec_low
            or "privatecompany7 fetch failed" in rec_low
            or "recording check unavailable" in rec_low
        ):
            issues.append(recording_check)
            if "recording check unavailable" in rec_low:
                labels.append("Recording check unavailable")
        else:
            issues.append(recording_check)
            labels.append("Missing recording")

    vin_finding = _vin_finding_for_row(row)
    if vin_finding:
        issues.append(vin_finding)
        if "needs to be verified" in vin_finding.lower():
            labels.append("VIN Needs to Be Verified")
        else:
            labels.append("Missing VIN")

    product_check = _cell(row, "Product Check")
    if product_check:
        from source.ck_a_product import product_check_is_agent_issue

        if product_check_is_agent_issue(
            product_check=product_check,
            product=_cell(row, "Product Name", "Product_Live"),
            coverage=_cell(row, "Coverage", "Coverage_Live"),
            loan_id=_cell(row, "Loan ID", "LoanID_Live"),
        ):
            issues.append(_product_wrong_issue_text(row, product_check))
            low = product_check.lower()
            if "autoplan 5 not eligible" in low:
                # v1.8.242 - Autoplan 5 over 275,000 miles / 25 model years. Counts as
                # Incorrect Product, but not as a missed PrivateCompany2 conversion ("Wrongly Sold M2M").
                labels.append("Autoplan 5 not eligible")
            else:
                if "should not have a loan" in low or "addon1 policy should not have" in low:
                    labels.append("Addon1 loan")
                labels.append("Product wrong")

    term_check = _cell(row, "Term Check")
    if term_check:
        lower = term_check.lower()
        if "finance months incorrect" in lower or (
            lower not in _BOOL_OK and "incorrect" in lower and "term" in lower
        ):
            issues.append(term_check)
            labels.append("Finance Months Incorrect")

    cc_check = _cell(row, "CC Check")
    if cc_check:
        low = cc_check.lower()
        if "no payment method" in low or "no cc on file" in low:
            issues.append(cc_check)
            labels.append("No payment method")
        elif "ach overrode" in low:
            issues.append(cc_check)
            labels.append("ACH overrode CC")

    ach_check = _cell(row, "ACH Check")
    if ach_check:
        low = ach_check.lower()
        if "ach savings" in low:
            issues.append(ach_check)
            labels.append("Wrong ACH")
        elif "incomplete ach" in low:
            issues.append(ach_check)
            labels.append("Incomplete ACH")
    else:
        ach_text = _cell(row, "ACH Savings", "Payment Source")
        if ach_text and "ach savings" in ach_text.lower():
            issues.append("Wrong ACH — ACH Savings on file")
            labels.append("Wrong ACH")

    price_check = _pricing_check_for_row(row)
    if price_check:
        issues.append(price_check)
        labels.append("Invalid price")

    full_waive, waive_label = _full_waive_issue(row)
    if full_waive:
        issues.append(full_waive)
        labels.append(waive_label)

    mileage_check = _mileage_zero_issue(row)
    if mileage_check:
        issues.append(mileage_check)
        labels.append("Mileage ends in zeroes")

    return issues, labels, fp_display or "", pay_display


def _mileage_match_cell(row: dict[str, Any]) -> str:
    """Mileage Match column - blank on Home / Consumer Electronics / Addon1 plans (v1.8.241)."""
    src = _BOT_ROOT / "source"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from ck_a_mileage import mileage_non_vehicle_product_for_row  # noqa: WPS433

    if mileage_non_vehicle_product_for_row(row):
        return ""
    return _cell(row, "Mileage Match", "Mileage_Match")


def _mileage_zero_issue(row: dict[str, Any]) -> str:
    """Mileage Check column, or replay the trailing-zero rule from the odometer columns.

    v1.8.240 - Home / Consumer Electronics plans never show a mileage issue (no false flags).
    v1.8.241 (Owner 10/29: "addon 1 should skip mileage flags") - Addon1 plans too.
    """
    src = _BOT_ROOT / "source"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from ck_a_mileage import (  # noqa: WPS433
        mileage_non_vehicle_product_for_row,
        trailing_zero_mileage_finding,
    )

    if mileage_non_vehicle_product_for_row(row):
        return ""
    explicit = _cell(row, "Mileage Check", "Mileage_Check")
    if explicit:
        return explicit
    odometer = _cell(row, "Odometer", "Mileage_Label")
    vehicle = _cell(row, "Vehicle Odometer", "Mileage_Vehicle")
    if not odometer and not vehicle:
        return ""
    return trailing_zero_mileage_finding(odometer, vehicle)


FULL_WAIVE_LABEL = "Full down payment waived"
PART_WAIVE_LABEL = "Down payment waived 15% or more"
# Owner 11/04: "also include any waived percentages over 15%", then "Includes any waived down payment 15% or more"
WAIVE_PCT_MIN = 15.0


def _full_waive_issue(row: dict[str, Any]) -> tuple[str, str]:
    """v1.8.243 (Owner 11/04): too much of the down payment was waived - flag under Pricing.

    Returns (issue text, label), or ("", "") when there is nothing to flag.
    Full waive  = Waived Down Payment > 0 and Down Payment Charged blank/0.
    15% or more = waived / (waived + charged) >= 15%  (exactly 15% flags).
    Rows without the Down Payment Charged column (runs before v1.8.243) never flag - no guessing.
    """
    if "Down Payment Charged" not in row:
        return "", ""
    waived = _parse_money(row.get("Waived Down Payment"))
    if waived <= 0:
        return "", ""
    charged = _parse_money(row.get("Down Payment Charged"))
    if charged <= 0:
        return f"Full down payment waived (${waived:,.2f} waived, $0.00 charged)", FULL_WAIVE_LABEL
    pct = 100.0 * waived / (waived + charged)
    if round(pct, 2) >= WAIVE_PCT_MIN:
        return (f"Down payment {pct:.1f}% waived (${waived:,.2f} waived of ${waived + charged:,.2f})",
                PART_WAIVE_LABEL)
    return "", ""


def _pricing_check_for_row(row: dict[str, Any]) -> str:
    """Price Check column, or replay thresholds from Finance Payment + Total Cost."""
    explicit = _cell(row, "Price Check", "Pricing_Check")
    if explicit:
        return explicit
    finance = _cell(row, "Finance Payment", "FinancePayment_Live")
    total = _cell(row, "Total Cost", "TotalCost_Live")
    if not finance and not total:
        return ""
    src = _BOT_ROOT / "source"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from ck_a_pricing import evaluate_pricing_review  # noqa: WPS433

    return evaluate_pricing_review(finance, total).get("Pricing_Check") or ""



def collect_findings(
    rows: list[dict[str, Any]],
    *,
    lookup: dict[str, dict[str, str]] | None = None,
    sales_log: Path | None = None,
) -> dict[str, Any]:
    if lookup is None:
        lookup = load_manager_lookup(sales_log)
    problem_rows: list[dict[str, Any]] = []
    scan_rows: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    waived_total = 0.0
    waived_count = 0
    m2m = 0
    conversion_eligible = 0
    data_issues = 0
    contract_status_checked = False
    pricing_checked = False
    contract_status_counts: Counter[str] = Counter()
    team_stats: dict[str, dict[str, Any]] = {}

    def bucket(team: str) -> dict[str, Any]:
        key = team or "(unmatched)"
        if key not in team_stats:
            team_stats[key] = _empty_stats()
        return team_stats[key]

    def bump(
        stats: dict[str, Any],
        *,
        is_m2m: bool,
        eligible: bool,
        waived: float,
        has_issue: bool,
        labels: list[str],
    ) -> None:
        stats["sales"] += 1
        if is_m2m:
            stats["m2m"] += 1
        if eligible:
            stats["conversion_eligible"] = int(stats.get("conversion_eligible") or 0) + 1
        if waived:
            stats["waived"] += 1
            stats["waived_total"] += waived
        if has_issue:
            stats["issues"] += 1
        if labels:
            stats["data_issues"] = int(stats.get("data_issues") or 0) + 1
        seen: set[str] = set()
        for label in labels:
            if label in seen:
                continue
            seen.add(label)
            key = ISSUE_STAT_KEYS.get(label)
            if key:
                stats[key] = int(stats.get(key) or 0) + 1

    for row in rows:
        team = team_for_row(row, lookup)
        stats = bucket(team)
        agent = agent_code_for_row(row, lookup)
        agents = stats.setdefault("agents", {})
        if agent not in agents:
            agents[agent] = _empty_stats()
        is_m2m = _is_m2m(row)
        eligible = _is_conversion_eligible(row)
        if is_m2m:
            m2m += 1
        if eligible:
            conversion_eligible += 1
        waived = _parse_money(row.get("Waived Down Payment"))
        if waived:
            waived_total += waived
            waived_count += 1
        issues, labels, fp_display, pay_display = _issues_for_row(row)
        has_issue = bool(issues)
        unique_labels = list(dict.fromkeys(labels))
        if unique_labels:
            data_issues += 1
        bump(
            stats,
            is_m2m=is_m2m,
            eligible=eligible,
            waived=waived,
            has_issue=has_issue,
            labels=unique_labels,
        )
        bump(
            agents[agent],
            is_m2m=is_m2m,
            eligible=eligible,
            waived=waived,
            has_issue=has_issue,
            labels=unique_labels,
        )
        component_keys = failed_component_keys(unique_labels)
        _bump_checklist_components(stats, component_keys)
        _bump_checklist_components(agents[agent], component_keys)
        if _is_correct_product(row, component_keys):
            stats["product_correct"] = int(stats.get("product_correct") or 0) + 1
            agents[agent]["product_correct"] = int(agents[agent].get("product_correct") or 0) + 1
        # Pricing ran if the row carries the live price fields - an all-clear run then reads 0, not
        # "Not scanned" (the COMPLETE CSV drops the all-blank Price Check column when nothing was flagged).
        if _cell(row, "Price Check", "Pricing_Check", "Finance Payment", "FinancePayment_Live",
                 "Total Cost", "TotalCost_Live"):
            pricing_checked = True
        status_text = _contract_status_text(row).strip()
        if status_text:
            contract_status_checked = True
            contract_status_counts[status_text] += 1
        else:
            contract_status_counts["Status not scanned"] += 1
        if _is_canceled_contract(row):
            _bump_canceled_tally(stats)
            _bump_canceled_tally(agents[agent])
            counts[CONTRACT_CANCELED_LABEL] += 1
        for label in unique_labels:
            counts[label] += 1
        qid = _cell(row, "Quote ID", "QuoteId") or f"row-{len(scan_rows)}"
        scan_rows.append(
            {
                "quote": qid,
                "m2m": is_m2m,
                "has_issue": has_issue,
                "invalid_email": "Invalid email" in labels,
                "address_wrong": "Address wrong" in labels,
                "waived": waived,
            }
        )
        if not issues:
            continue
        first = _cell(row, "Customer First Name", "FirstName")
        last = _cell(row, "Customer Last Name", "LastName")
        customer = " ".join(p for p in (first, last) if p).strip()
        coverage = _cell(row, "Coverage")
        product = _cell(row, "Product Name", "Product")
        if coverage and product:
            cov_prod = f"{coverage} · {product}"
        else:
            cov_prod = coverage or product
        problem_rows.append(
            {
                "quote": _cell(row, "Quote ID", "QuoteId"),
                "customer": customer,
                "agent": _cell(row, "Agent"),
                "agent_code": agent,
                "second": _cell(row, "Second Agent"),
                "team": team,
                "email": _cell(row, "Email"),
                "address": format_address(row),
                "coverage_product": cov_prod,
                "effective": _cell(row, "Effective Date"),
                "first_pmt": fp_display,
                "pay_date": pay_display,
                "odometer": _cell(row, "Odometer", "Mileage_Label"),
                "vehicle_odometer": _cell(row, "Vehicle Odometer", "Mileage_Vehicle"),
                "mileage_match": _mileage_match_cell(row),
                "mileage_check": _mileage_zero_issue(row),
                "issues": issues,
                "labels": unique_labels,
                "failed_components": failed_component_titles(component_keys),
                "fix_needed": fix_needed_for_checklist(row, unique_labels),
            }
        )

    return {
        "scanned": len(rows),
        "m2m": m2m,
        "conversion_eligible": conversion_eligible,
        "data_issues": data_issues,
        "waived_total": round(waived_total, 2),
        "waived_count": waived_count,
        "issue_counts": dict(counts),
        "problem_rows": problem_rows,
        "team_stats": team_stats,
        "scan_rows": scan_rows,
        "contract_status_checked": contract_status_checked,
        "pricing_checked": pricing_checked,
        "contract_status_counts": dict(contract_status_counts),
    }


def team_summary_rows(findings: dict[str, Any]) -> list[dict[str, Any]]:
    """Constant Team Codes first (even at 0), then any extra codes from the scan."""
    stats = findings.get("team_stats") or {}
    used = set()
    rows: list[dict[str, Any]] = []
    for code in TEAM_CODES:
        used.add(code)
        s = stats.get(code) or {"sales": 0, "m2m": 0, "issues": 0, "waived": 0, "waived_total": 0.0}
        sales = int(s.get("sales") or 0)
        m2m = int(s.get("m2m") or 0)
        rows.append(
            {
                "team": code,
                "sales": sales,
                "m2m": m2m,
                "convert": round(100.0 * m2m / sales) if sales else 0,
                "constant": True,
            }
        )
    extras = []
    for code, s in stats.items():
        if code in used:
            continue
        sales = int(s.get("sales") or 0)
        m2m = int(s.get("m2m") or 0)
        extras.append(
            {
                "team": code,
                "sales": sales,
                "m2m": m2m,
                "convert": round(100.0 * m2m / sales) if sales else 0,
                "constant": False,
            }
        )
    extras.sort(key=lambda r: (-r["sales"], r["team"]))
    return rows + extras


def issue_sheet_rows(findings: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for row in findings.get("problem_rows") or []:
        out.append(
            {
                "Quote ID": row.get("quote") or "",
                "Agent": row.get("agent") or "",
                "Second Agent": row.get("second") or "",
                "Team Code": row.get("team") or "",
                "Email": row.get("email") or "",
                "Address": row.get("address") or "",
                "Effective Date": row.get("effective") or "",
                "First Pmt": row.get("first_pmt") or "",
                "Pay Date": row.get("pay_date") or "",
                "Odometer": row.get("odometer") or "",
                "Vehicle Odometer": row.get("vehicle_odometer") or "",
                "Mileage Match": row.get("mileage_match") or "",
                "Mileage Check": row.get("mileage_check") or "",
                "Issues": " · ".join(row.get("issues") or []),
            }
        )
    return out


TEAM_TALLY_COLUMNS = [
    "Team",
    "Total Sales",
    QUALIFIED_SALES_HEADER,
    "Manual Conversion Rate",
    "Waived",
    "Waived $",
] + list(_issue_table_headers())
AGENT_TALLY_COLUMNS = [
    "Team",
    "Agent",
    "Total Sales",
    QUALIFIED_SALES_HEADER,
    "Manual Conversion Rate",
    "Waived",
    "Waived $",
] + list(_issue_table_headers())


def _ordered_teams(findings: dict[str, Any]) -> list[str]:
    stats = findings.get("team_stats") or {}
    order = list(TEAM_CODES)
    for code in sorted(stats, key=lambda c: (-int((stats.get(c) or {}).get("sales") or 0), c)):
        if code not in order:
            order.append(code)
    return order


def _data_pct(sales: int, stats: dict[str, Any]) -> int:
    return round(100.0 * int(stats.get("data_issues") or 0) / sales) if sales else 0


def _tally_dict(s: dict[str, Any], findings: dict[str, Any] | None = None) -> dict[str, Any]:
    sales = int(s.get("sales") or 0)
    eligible = int(s.get("conversion_eligible") or 0)
    wrong = int(s.get("product_wrong") or 0)
    out: dict[str, Any] = {
        "Total Sales": sales,
        QUALIFIED_SALES_HEADER: eligible,
        "Manual Conversion Rate": _manual_conversion_pct(wrong, eligible),
        "Waived": int(s.get("waived") or 0),
        "Waived $": round(float(s.get("waived_total") or 0), 2),
    }
    for header, _, key in ISSUE_TALLY_SPEC:
        if key != CONTRACT_CANCELED_KEY:
            out[header] = int(s.get(key) or 0)
        if key == MISSING_RECORDING_KEY:
            out[DATA_PCT_HEADER] = f"{_data_pct(sales, s)}%"
        if key == CONTRACT_CANCELED_KEY:
            out[CANCEL_PCT_HEADER] = _cancel_pct_display(sales, s, findings)
    return out


def team_tally_rows(findings: dict[str, Any]) -> list[dict[str, Any]]:
    stats = findings.get("team_stats") or {}
    rows = []
    for team in _ordered_teams(findings):
        rec = _tally_dict(stats.get(team) or {}, findings)
        rec["Team"] = team
        rows.append(rec)
    scanned = int(findings.get("scanned") or 0)
    eligible = int(findings.get("conversion_eligible") or 0)
    counts = findings.get("issue_counts") or {}
    wrong = int(counts.get("Product wrong") or 0)
    total_row: dict[str, Any] = {
        "Team": "Total",
        "Total Sales": scanned,
        QUALIFIED_SALES_HEADER: eligible,
        "Manual Conversion Rate": _manual_conversion_pct(wrong, eligible),
        "Waived": int(findings.get("waived_count") or 0),
        "Waived $": round(float(findings.get("waived_total") or 0), 2),
    }
    for header, label, key in ISSUE_TALLY_SPEC:
        if key != CONTRACT_CANCELED_KEY:
            total_row[header] = int(counts.get(label) or 0)
        if key == MISSING_RECORDING_KEY:
            total_row[DATA_PCT_HEADER] = f"{_data_pct(scanned, {'data_issues': int(findings.get('data_issues') or 0)})}%"
        if key == CONTRACT_CANCELED_KEY:
            total_row[CANCEL_PCT_HEADER] = _cancel_pct_display(
                scanned,
                {CONTRACT_CANCELED_KEY: int(counts.get(CONTRACT_CANCELED_LABEL) or 0)},
                findings,
            )
    rows.append(total_row)
    return rows


def agent_tally_rows(findings: dict[str, Any]) -> list[dict[str, Any]]:
    stats = findings.get("team_stats") or {}
    rows = []
    for team in _ordered_teams(findings):
        agents = (stats.get(team) or {}).get("agents") or {}
        for name, a in sorted(agents.items(), key=lambda item: (-int(item[1].get("sales") or 0), item[0])):
            rec = _tally_dict(a, findings)
            rec["Team"] = team
            rec["Agent"] = name
            rows.append(rec)
    return rows


def build_issues_csv(findings: dict[str, Any]) -> bytes:
    from io import StringIO

    buf = StringIO()
    writer = csv.DictWriter(buf, fieldnames=ISSUES_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in issue_sheet_rows(findings):
        writer.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


def _pct(m2m: int, sales: int) -> int:
    return round(100.0 * m2m / sales) if sales else 0


def _num_cell(value: str, *, bg: str, bold: bool = False, color: str = _INK) -> str:
    weight = "700" if bold else "400"
    return (
        f'<td style="padding:3px 5px;background:{bg};color:{color};font-weight:{weight};'
        f'font-size:11px;text-align:center;border:1px solid #111;">{value}</td>'
    )


def _text_cell(value: str, *, bg: str, bold: bool = False, align: str = "center", color: str = _INK) -> str:
    weight = "700" if bold else "400"
    return (
        f'<td style="padding:3px 5px;background:{bg};color:{color};font-weight:{weight};'
        f'font-size:11px;text-align:{align};border:1px solid #111;">{escape(value)}</td>'
    )


def _metric_cells(
    sales: int,
    stats: dict[str, Any],
    *,
    bg: str,
    bold: bool = False,
    color: str = _INK,
    findings: dict[str, Any] | None = None,
) -> str:
    eligible = int(stats.get("conversion_eligible") or 0)
    wrong = int(stats.get("product_wrong") or 0)
    cells = (
        _num_cell(f"{sales:,}", bg=bg, bold=bold, color=color)
        + _num_cell(f"{eligible:,}", bg=bg, bold=bold, color=color)
        + _num_cell(_manual_conversion_pct(wrong, eligible), bg=bg, bold=bold, color=color)
    )
    for _header, _label, key in ISSUE_TALLY_SPEC:
        if key != CONTRACT_CANCELED_KEY:
            cells += _num_cell(f"{int(stats.get(key) or 0):,}", bg=bg, bold=bold, color=color)
        if key == MISSING_RECORDING_KEY:
            cells += _num_cell(
                f"{_data_pct(sales, stats)}%",
                bg=bg,
                bold=bold,
                color=color,
            )
        if key == CONTRACT_CANCELED_KEY:
            cells += _num_cell(
                _cancel_pct_display(sales, stats, findings),
                bg=bg,
                bold=bold,
                color=color,
            )
    return cells


def _issue_summary_items(findings: dict[str, Any]) -> list[tuple[str, str]]:
    counts = findings.get("issue_counts") or {}
    scanned = int(findings.get("scanned") or 0)
    items: list[tuple[str, str]] = []
    for header, label, key in ISSUE_TALLY_SPEC:
        if key != CONTRACT_CANCELED_KEY:
            items.append((header, f"{int(counts.get(label) or 0):,}"))
        if key == MISSING_RECORDING_KEY:
            items.append(
                (
                    DATA_PCT_HEADER,
                    f"{_data_pct(scanned, {'data_issues': int(findings.get('data_issues') or 0)})}%",
                )
            )
        if key == CONTRACT_CANCELED_KEY:
            items.append(
                (
                    CANCEL_PCT_HEADER,
                    _cancel_pct_display(
                        scanned,
                        {CONTRACT_CANCELED_KEY: int(counts.get(CONTRACT_CANCELED_LABEL) or 0)},
                        findings,
                    ),
                )
            )
    return items



def _monday_week_start(when: datetime) -> str:
    """ISO date string for Monday of the week containing `when` (America/Chicago)."""
    local = when if when.tzinfo else when.replace(tzinfo=WEEK_TZ)
    local = local.astimezone(WEEK_TZ)
    monday = (local - timedelta(days=local.weekday())).date()
    return monday.isoformat()


def load_week_store(path: Path | None = None) -> dict[str, Any]:
    store_path = path or WEEK_STORE
    if not store_path.is_file():
        return {"week_start": "", "quotes": {}}
    try:
        data = json.loads(store_path.read_text(encoding="utf-8"))
    except Exception:
        return {"week_start": "", "quotes": {}}
    if not isinstance(data, dict):
        return {"week_start": "", "quotes": {}}
    data.setdefault("week_start", "")
    data.setdefault("quotes", {})
    return data


def upsert_week_store(
    findings: dict[str, Any],
    when: datetime,
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """Upsert this run's quotes into the current Mon–Sun CT week store."""
    store_path = path or WEEK_STORE
    week_start = _monday_week_start(when)
    store = load_week_store(store_path)
    if store.get("week_start") != week_start:
        store = {"week_start": week_start, "quotes": {}}
    quotes = store.setdefault("quotes", {})
    for row in findings.get("scan_rows") or []:
        qid = str(row.get("quote") or "").strip()
        if not qid:
            continue
        quotes[qid] = {
            "m2m": bool(row.get("m2m")),
            "has_issue": bool(row.get("has_issue")),
            "invalid_email": bool(row.get("invalid_email")),
            "address_wrong": bool(row.get("address_wrong")),
            "waived": float(row.get("waived") or 0),
        }
    store["week_start"] = week_start
    try:
        store_path.parent.mkdir(parents=True, exist_ok=True)
        store_path.write_text(json.dumps(store, indent=2), encoding="utf-8")
    except Exception:
        pass
    return store


def week_findings_from_store(store: dict[str, Any]) -> dict[str, Any]:
    quotes = store.get("quotes") or {}
    scanned = len(quotes)
    m2m = sum(1 for q in quotes.values() if q.get("m2m"))
    invalid = sum(1 for q in quotes.values() if q.get("invalid_email"))
    address = sum(1 for q in quotes.values() if q.get("address_wrong"))
    problem = [q for q in quotes.values() if q.get("has_issue")]
    waived_vals = [float(q.get("waived") or 0) for q in quotes.values() if float(q.get("waived") or 0)]
    return {
        "scanned": scanned,
        "m2m": m2m,
        "waived_total": round(sum(waived_vals), 2),
        "waived_count": len(waived_vals),
        "issue_counts": {"Invalid email": invalid, "Address wrong": address},
        "problem_rows": problem,
        "team_stats": {},
        "week_start": store.get("week_start") or "",
    }


def load_tally_store(path: Path | None = None) -> dict[str, Any]:
    store_path = path or TALLY_STORE
    if not store_path.is_file():
        return {"quotes": {}}
    try:
        data = json.loads(store_path.read_text(encoding="utf-8"))
    except Exception:
        return {"quotes": {}}
    if not isinstance(data, dict):
        return {"quotes": {}}
    quotes = data.get("quotes") or {}
    if not isinstance(quotes, dict):
        quotes = {}
    return {"quotes": quotes}


def _quote_tally_record(
    row: dict[str, Any],
    lookup: dict[str, dict[str, str]],
    when: datetime,
) -> tuple[str, dict[str, Any]]:
    qid = _cell(row, "Quote ID", "QuoteId")
    if not qid:
        return "", {}
    _issues, labels, _, _ = _issues_for_row(row)
    unique_labels = list(dict.fromkeys(labels))
    local = when if when.tzinfo else when.replace(tzinfo=WEEK_TZ)
    return qid, {
        "team": team_for_row(row, lookup) or "(unmatched)",
        "agent": _cell(row, "Agent") or "(unknown)",
        "m2m": _is_m2m(row),
        "issue_labels": unique_labels,
        "has_issue": bool(_issues),
        "contract_canceled": _is_canceled_contract(row),
        "waived": _parse_money(row.get("Waived Down Payment")),
        "last_run_at": local.astimezone(WEEK_TZ).isoformat(),
    }


def upsert_tally_store(
    rows: list[dict[str, Any]],
    when: datetime,
    *,
    path: Path | None = None,
    lookup: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Merge this run's quotes into the rolling team/agent tally (dedup by Quote ID)."""
    store_path = path or TALLY_STORE
    store = load_tally_store(store_path)
    quotes = store.setdefault("quotes", {})
    lookup = lookup if lookup is not None else load_manager_lookup()
    for row in rows:
        qid, rec = _quote_tally_record(row, lookup, when)
        if qid and rec:
            quotes[qid] = rec
    try:
        store_path.parent.mkdir(parents=True, exist_ok=True)
        store_path.write_text(json.dumps(store, indent=2), encoding="utf-8")
    except Exception:
        pass
    return store


def clear_tally_store(*, path: Path | None = None) -> None:
    """Reset cumulative team tally — call when Owner asks to clear."""
    store_path = path or TALLY_STORE
    store_path.write_text(json.dumps({"quotes": {}}, indent=2) + "\n", encoding="utf-8")


def tally_findings_from_store(
    store: dict[str, Any] | None = None,
    *,
    path: Path | None = None,
) -> dict[str, Any]:
    """Rebuild team_stats + issue_counts from the cumulative quote store."""
    data = store if store is not None else load_tally_store(path)
    quotes = data.get("quotes") or {}
    team_stats: dict[str, dict[str, Any]] = {}
    counts: Counter[str] = Counter()
    waived_total = 0.0
    waived_count = 0
    m2m = 0
    data_issues = 0

    def bucket(team: str) -> dict[str, Any]:
        key = team or "(unmatched)"
        if key not in team_stats:
            team_stats[key] = _empty_stats()
        return team_stats[key]

    def bump(
        stats: dict[str, Any],
        *,
        is_m2m: bool,
        waived: float,
        has_issue: bool,
        labels: list[str],
    ) -> None:
        stats["sales"] += 1
        if is_m2m:
            stats["m2m"] += 1
        if waived:
            stats["waived"] += 1
            stats["waived_total"] += waived
        if has_issue:
            stats["issues"] += 1
        if labels:
            stats["data_issues"] = int(stats.get("data_issues") or 0) + 1
        seen: set[str] = set()
        for label in labels:
            if label in seen:
                continue
            seen.add(label)
            key = ISSUE_STAT_KEYS.get(label)
            if key:
                stats[key] = int(stats.get(key) or 0) + 1

    for rec in quotes.values():
        if not isinstance(rec, dict):
            continue
        team = str(rec.get("team") or "(unmatched)")
        agent = str(rec.get("agent") or "(unknown)")
        stats = bucket(team)
        agents = stats.setdefault("agents", {})
        if agent not in agents:
            agents[agent] = _empty_stats()
        is_m2m_row = bool(rec.get("m2m"))
        if is_m2m_row:
            m2m += 1
        waived = float(rec.get("waived") or 0)
        if waived:
            waived_total += waived
            waived_count += 1
        labels = list(rec.get("issue_labels") or [])
        has_issue = bool(rec.get("has_issue"))
        if labels:
            data_issues += 1
        bump(
            stats,
            is_m2m=is_m2m_row,
            waived=waived,
            has_issue=has_issue,
            labels=labels,
        )
        bump(
            agents[agent],
            is_m2m=is_m2m_row,
            waived=waived,
            has_issue=has_issue,
            labels=labels,
        )
        if rec.get("contract_canceled"):
            _bump_canceled_tally(stats)
            _bump_canceled_tally(agents[agent])
            counts[CONTRACT_CANCELED_LABEL] += 1
        for label in dict.fromkeys(labels):
            counts[label] += 1

    return {
        "scanned": len(quotes),
        "m2m": m2m,
        "data_issues": data_issues,
        "waived_total": round(waived_total, 2),
        "waived_count": waived_count,
        "issue_counts": dict(counts),
        "problem_rows": [],
        "team_stats": team_stats,
        "scan_rows": [],
        "contract_status_checked": True,
    }


def _top_summary(findings: dict[str, Any]) -> str:
    """Summary metrics in a bordered Metric|Value table (same navy/grey as team table)."""
    scanned = int(findings.get("scanned") or 0)
    eligible = int(findings.get("conversion_eligible") or 0)
    wrong = int((findings.get("issue_counts") or {}).get("Product wrong") or 0)
    n_issues = len(findings.get("problem_rows") or [])
    items = [
        ("Total Sales", f"{scanned:,}"),
        (QUALIFIED_SALES_HEADER, f"{eligible:,}"),
        ("Manual Conversion Rate", _manual_conversion_pct(wrong, eligible)),
        *_issue_summary_items(findings),
        ("Policies w/ issues", f"{n_issues:,} ({_pct(n_issues, scanned)}%)"),
    ]
    # Same palette as team table (navy/grey/ink); distinction = 2-col Metric|Value
    # with grey label column + white value column (team table is multi-col metric grid).
    border = "1px solid #111"
    head = (
        "<tr>"
        f'<td style="padding:6px 10px;background:{_NAVY};color:#fff;font-weight:700;'
        f'font-size:11px;text-align:left;border:{border};">Metric</td>'
        f'<td style="padding:6px 10px;background:{_NAVY};color:#fff;font-weight:700;'
        f'font-size:11px;text-align:right;border:{border};">Value</td>'
        "</tr>"
    )
    rows = ""
    for i, (lab, val) in enumerate(items):
        # Slight grey shift on alternate value cells — still in the same grey family
        label_bg = "#e5e7eb"
        value_bg = "#f3f4f6" if i % 2 == 1 else "#ffffff"
        rows += (
            "<tr>"
            f'<td style="padding:5px 10px;background:{label_bg};color:{_INK};font-size:12px;'
            f'text-align:left;border:{border};font-weight:600;">{escape(lab)}</td>'
            f'<td style="padding:5px 10px;background:{value_bg};color:{_INK};font-size:12px;'
            f'text-align:right;font-variant-numeric:tabular-nums;border:{border};'
            f'">{escape(val)}</td>'
            "</tr>"
        )
    return (
        f'<table cellpadding="0" cellspacing="0" '
        f'style="margin:0 0 18px;border-collapse:collapse;min-width:300px;width:100%;">{head}{rows}</table>'
    )


def _priority_manual_fixes_items(findings: dict[str, Any]) -> list[tuple[str, int, str]]:
    """Top manual-fix categories for the email priority panel."""
    counts = findings.get("issue_counts") or {}
    return [
        (
            "Miss Recording",
            int(counts.get("Missing recording") or 0),
            FIX_NEEDED_BY_LABEL["Missing recording"],
        ),
        (
            "Wrongly Sold M2M",
            int(counts.get("Product wrong") or 0),
            FIX_NEEDED_BY_LABEL["Product wrong"],
        ),
        (
            "Invalid Email",
            int(counts.get("Invalid email") or 0),
            FIX_NEEDED_BY_LABEL["Invalid email"],
        ),
        (
            "Address",
            int(counts.get("Address wrong") or 0),
            FIX_NEEDED_BY_LABEL["Address wrong"],
        ),
        (
            "ACH Present, No card",
            int(counts.get("ACH overrode CC") or 0),
            FIX_NEEDED_BY_LABEL["ACH overrode CC"],
        ),
        (
            "VIN Verify",
            int(counts.get("VIN Needs to Be Verified") or 0),
            FIX_NEEDED_BY_LABEL["VIN Needs to Be Verified"],
        ),
    ]


def _priority_manual_fixes_panel(findings: dict[str, Any]) -> str:
    """Right-side summary — counts + fix instructions for top manual work items."""
    border = "1px solid #111"
    items = _priority_manual_fixes_items(findings)
    blocks = ""
    for i, (label, count, fix_text) in enumerate(items):
        bg = "#ffffff" if i % 2 == 0 else "#f3f4f6"
        blocks += (
            f'<div style="padding:10px 12px;background:{bg};border-left:4px solid {_NAVY};'
            f'margin:0 0 8px;border:{border};">'
            f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">'
            f"<tr>"
            f'<td style="font-size:12px;font-weight:700;color:{_INK};">{escape(label)}</td>'
            f'<td style="font-size:20px;font-weight:700;color:{_NAVY};text-align:right;'
            f'font-variant-numeric:tabular-nums;">{count:,}</td>'
            f"</tr></table>"
            f'<div style="font-size:11px;color:#4b5563;margin-top:6px;line-height:1.4;">'
            f"{escape(fix_text)}</div>"
            f"</div>"
        )
    return (
        f'<div style="margin:0 0 18px;">'
        f'<div style="font-size:13px;font-weight:700;color:{_NAVY};margin:0 0 10px;">'
        f"Priority manual fixes</div>"
        f"{blocks}"
        f"</div>"
    )


def _summary_row(findings: dict[str, Any]) -> str:
    """Metrics table (left) + priority manual fixes panel (right)."""
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;margin:0 0 18px;">'
        f"<tr>"
        f'<td width="42%" valign="top" style="padding-right:12px;">{_top_summary(findings)}</td>'
        f'<td width="58%" valign="top" style="padding-left:4px;">'
        f"{_priority_manual_fixes_panel(findings)}"
        f"</td>"
        f"</tr></table>"
    )


def _priority_manual_fixes_plain(findings: dict[str, Any]) -> list[str]:
    lines = ["Priority manual fixes:"]
    for label, count, fix_text in _priority_manual_fixes_items(findings):
        lines.append(f"  {label}: {count:,} — {fix_text}")
    return lines


def _teams_only_table(findings: dict[str, Any]) -> str:
    """Team header totals only (MX/RT/V07…) — no agent detail rows."""
    headers = EMAIL_TABLE_HEADERS
    head = (
        "<tr>"
        + "".join(
            f'<td style="padding:5px 6px;background:{_NAVY};color:#fff;font-weight:700;'
            f'font-size:11px;text-align:center;border:1px solid #111;">{escape(h)}</td>'
            for h in headers
        )
        + "</tr>"
    )
    stats = findings.get("team_stats") or {}
    body = ""
    _GROUP = "#4b5563"
    _GROUP_BG = "#6b7280"
    team_order = [
        code
        for code in sorted(stats, key=lambda c: (-int((stats.get(c) or {}).get("sales") or 0), c))
        if int((stats.get(code) or {}).get("sales") or 0) > 0
    ]
    for team in team_order:
        s = stats.get(team) or {}
        sales = int(s.get("sales") or 0)
        body += (
            "<tr>"
            + _text_cell(team, bg=_GROUP, bold=True, color="#fff")
            + _text_cell("NA", bg=_GROUP, bold=True, color="#fff")
            + _metric_cells(sales, s, bg=_GROUP_BG, bold=True, color="#fff", findings=findings)
            + "</tr>"
        )
    scanned = int(findings.get("scanned") or 0)
    total_stats = _empty_stats()
    counts = findings.get("issue_counts") or {}
    for _header, label, key in ISSUE_TALLY_SPEC:
        total_stats[key] = int(counts.get(label) or 0)
    total_stats["conversion_eligible"] = int(findings.get("conversion_eligible") or 0)
    body += (
        "<tr>"
        + _text_cell("Total", bg=_NAVY, bold=True, color="#fff")
        + _text_cell("", bg=_NAVY, color="#fff")
        + _metric_cells(scanned, total_stats, bg=_NAVY, bold=True, color="#fff", findings=findings)
        + "</tr>"
    )
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;border:1px solid #111;margin:0 0 18px;">'
        + head + body + "</table>"
    )


def _team_table(findings: dict[str, Any]) -> str:
    headers = EMAIL_TABLE_HEADERS
    head = (
        "<tr>"
        + "".join(
            f'<td style="padding:5px 6px;background:{_NAVY};color:#fff;font-weight:700;'
            f'font-size:11px;text-align:center;border:1px solid #111;">{escape(h)}</td>'
            for h in headers
        )
        + "</tr>"
    )
    stats = findings.get("team_stats") or {}
    body = ""
    team_order = []
    for code in sorted(stats, key=lambda c: (-int((stats.get(c) or {}).get("sales") or 0), c)):
        if int((stats.get(code) or {}).get("sales") or 0) <= 0:
            continue
        team_order.append(code)

    _GROUP = "#4b5563"
    _GROUP_BG = "#6b7280"
    _ALT = "#e8f1fb"

    for team in team_order:
        s = stats.get(team) or _empty_stats()
        sales = int(s.get("sales") or 0)
        body += (
            "<tr>"
            + _text_cell(team, bg=_GROUP, bold=True, color="#fff")
            + _text_cell("NA", bg=_GROUP, bold=True, color="#fff")
            + _metric_cells(sales, s, bg=_GROUP_BG, bold=True, color="#fff", findings=findings)
            + "</tr>"
        )
        agents = s.get("agents") or {}
        ordered = sorted(
            agents.items(),
            key=lambda item: (-int(item[1].get("sales") or 0), item[0]),
        )
        for i, (name, a) in enumerate(ordered):
            bg = _VALUE if i % 2 == 0 else _ALT
            a_sales = int(a.get("sales") or 0)
            body += (
                "<tr>"
                + _text_cell(team, bg=bg, bold=True)
                + _text_cell(name, bg=bg, align="left")
                + _metric_cells(a_sales, a, bg=bg, bold=False, findings=findings)
                + "</tr>"
            )

    scanned = int(findings.get("scanned") or 0)
    total_stats = _empty_stats()
    counts = findings.get("issue_counts") or {}
    for _header, label, key in ISSUE_TALLY_SPEC:
        total_stats[key] = int(counts.get(label) or 0)
    total_stats["data_issues"] = int(findings.get("data_issues") or 0)
    total_stats["conversion_eligible"] = int(findings.get("conversion_eligible") or 0)
    body += (
        "<tr>"
        + _text_cell("Total", bg=_NAVY, bold=True, color="#fff")
        + _text_cell("", bg=_NAVY, color="#fff")
        + _metric_cells(scanned, total_stats, bg=_NAVY, bold=True, color="#fff", findings=findings)
        + "</tr>"
    )
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;border:1px solid #111;">'
        + head + body + "</table>"
    )


def build_html_legacy(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    week: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    stamp = when.strftime("%A, %B %d, %Y · %I:%M %p").replace(" 0", " ")
    full = full_findings or run_findings
    n_issues = len(full.get("problem_rows") or [])
    section = (
        lambda title: (
            f'<div style="font-size:13px;font-weight:700;color:{_NAVY};'
            f'margin:0 0 8px;">{escape(title)}</div>'
        )
    )
    block_title = summary_title or _run_summary_title(when)
    block_subtitle = summary_subtitle or _run_summary_subtitle(when, full)
    subtitle = (
        f'<div style="font-size:11px;color:#4b5563;margin:-4px 0 10px;">'
        f'{escape(block_subtitle)}</div>'
    )
    # week arg kept for API compat but not rendered (Owner removed Week-to-date table)
    _ = week
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;font-family:{_FONT};">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:980px;margin:0 auto;background:#fff;border-radius:10px;border:1px solid #9ca3af;overflow:hidden;">
<tr><td style="background:#d1d5db;padding:20px 24px;">
  {_email_header_html(on_navy=False)}
  <div style="font-size:0.78rem;color:#4b5563;margin-top:6px;">{escape(stamp)}</div>
</td></tr>
<tr><td style="padding:20px 24px 24px;">
  {section(block_title)}
  {subtitle}
  {_summary_row(full)}
  {section("TEAMS + AGENTS")}
  {_team_table(full)}
  <p style="margin:16px 0 0;font-size:12px;color:#4b5563;">
    Problem policies (this run CSV): {n_issues:,}. Fixes + Detail + Agent Tally sheets attached.
  </p>
</td></tr></table></body></html>"""


def build_plain_legacy(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    full = full_findings or run_findings
    scanned = int(full.get("scanned") or 0)
    eligible = int(full.get("conversion_eligible") or 0)
    wrong = int((full.get("issue_counts") or {}).get("Product wrong") or 0)
    issue_headers = " | ".join(_issue_table_headers())
    lines = [
        *_email_plain_head(),
        when.strftime("%A, %B %d, %Y · %I:%M %p").replace(" 0", " "),
        "",
        summary_title or _run_summary_title(when),
        summary_subtitle or _run_summary_subtitle(when, full),
        "",
        f"Total Sales {scanned}",
        f"{QUALIFIED_SALES_HEADER} {eligible}",
        f"Manual Conversion Rate {_manual_conversion_pct(wrong, eligible)}",
    ]
    for header, val in _issue_summary_items(full):
        lines.append(f"{header} {val}")
    full_scanned = int(full.get("scanned") or 0)
    lines.extend(
        [
            f"Policies w/ issues {len(full.get('problem_rows') or [])} ({_pct(len(full.get('problem_rows') or []), full_scanned)}%)",
            "",
            *_priority_manual_fixes_plain(full),
            "",
            "Team tally (this run)",
            f"Team | Agent | Total Sales | {QUALIFIED_SALES_HEADER} | Manual Conversion Rate | {issue_headers}",
        ]
    )
    stats = full.get("team_stats") or {}
    team_order = [
        code
        for code in sorted(stats, key=lambda c: (-int((stats.get(c) or {}).get("sales") or 0), c))
        if int((stats.get(code) or {}).get("sales") or 0) > 0
    ]

    def _plain_row(team: str, agent: str, s: dict[str, Any]) -> str:
        sales = int(s.get("sales") or 0)
        row_eligible = int(s.get("conversion_eligible") or 0)
        wrong = int(s.get("product_wrong") or 0)
        parts = [team, agent, str(sales), str(row_eligible), _manual_conversion_pct(wrong, row_eligible)]
        for _header, _label, key in ISSUE_TALLY_SPEC:
            if key != CONTRACT_CANCELED_KEY:
                parts.append(str(int(s.get(key) or 0)))
            if key == MISSING_RECORDING_KEY:
                parts.append(f"{_data_pct(sales, s)}%")
            if key == CONTRACT_CANCELED_KEY:
                parts.append(_cancel_pct_display(sales, s, full))
        return " | ".join(parts)

    for team in team_order:
        s = stats.get(team) or _empty_stats()
        lines.append(_plain_row(team, "NA", s))
        for name, a in sorted((s.get("agents") or {}).items(), key=lambda item: (-int(item[1].get("sales") or 0), item[0])):
            lines.append(_plain_row(team, name, a))
    total_stats = _empty_stats()
    total_stats["sales"] = full_scanned
    total_stats["m2m"] = int(full.get("m2m") or 0)
    counts = full.get("issue_counts") or {}
    for _header, label, key in ISSUE_TALLY_SPEC:
        total_stats[key] = int(counts.get(label) or 0)
    total_stats["data_issues"] = int(full.get("data_issues") or 0)
    total_stats["conversion_eligible"] = int(full.get("conversion_eligible") or 0)
    lines.append(_plain_row("Total", "", total_stats))
    lines.append("")
    lines.append(
        f"problem policies (this run CSV) {len(full.get('problem_rows') or [])}. "
        "Fixes + Detail + Agent Tally sheets attached."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Redesigned email (2026-09-14) — heat ramp on issue cells; TEAMS + AGENTS nested
# like SAMPLE v6 (no standalone Issue Types ranked bars). Flip
# USE_REDESIGNED_EMAIL to False (or restore analysis_findings.py.bak_*) to
# go back to the exact previous email with no other code changes.
# ---------------------------------------------------------------------------

USE_REDESIGNED_EMAIL = True
# 8-component desk checklist (SALES CHECKLIST.pdf) — replaces v2 matrix when True.
USE_CHECKLIST_EMAIL = True
# Executive 640px Outlook-hardened layout — False keeps v1.8.174 classic checklist email.
USE_CHECKLIST_EMAIL_PRO_LAYOUT = False

_EMAIL_WIDTH = 640
_EMAIL_WIDTH_PRO = 980
_BORDER = "1px solid #111"

_SEV_RAMP = ["#ffffff", "#faf6f4", "#f3e6e1", "#ead5cd", "#dfbdb2", "#d4a396"]
# Kept for API compat; rollups use solid navy (not vivid heat).
_SEV_RAMP_POP = _SEV_RAMP

_ROLLUP_BLUE = "#cfe0f5"
_AGENT_ROW_A = "#ffffff"
_AGENT_ROW_B = "#e5e7eb"


def _sev_step(ratio: float, *, vivid: bool = False) -> int:
    _ = vivid  # rollups no longer use vivid heat; thresholds stay gentle for agent rows
    if ratio <= 0:
        return 0
    if ratio < 0.12:
        return 1
    if ratio < 0.28:
        return 2
    if ratio < 0.50:
        return 3
    if ratio < 0.75:
        return 4
    return 5


def _sev_bg(ratio: float, *, vivid: bool = False) -> str:
    _ = vivid
    return _SEV_RAMP[_sev_step(ratio)]


def _sev_fg(ratio: float, *, vivid: bool = False) -> str:
    _ = vivid
    # Stay dark text — soft ramp never needs white-on-red for readability.
    return _INK


def _status_for_pct(pct: int) -> tuple[str, str, str]:
    """Fixed status thresholds for a higher-is-worse rate metric — (bg, fg, label)."""
    if pct >= 50:
        return ("#b53232", "#ffffff", "Critical")
    if pct >= 25:
        return ("#cf5a44", "#ffffff", "Serious")
    if pct >= 10:
        return ("#e8a33d", "#111827", "Warning")
    return ("#3f7a4e", "#ffffff", "Good")


def _chip(label: str, bg: str, fg: str) -> str:
    return (
        f'<span style="display:inline-block;padding:2px 8px;border-radius:10px;'
        f'background:{bg};color:{fg};font-size:10px;font-weight:700;'
        f'letter-spacing:.02em;">{escape(label)}</span>'
    )


def _cell_plain(text: str, *, bold: bool = False, bg: str = "#ffffff") -> str:
    weight = "700" if bold else "400"
    return (
        f'<td style="padding:3px 5px;background:{bg};color:{_INK};font-weight:{weight};'
        f'font-size:11px;text-align:center;border:1px solid #111;'
        f'font-variant-numeric:tabular-nums;">{escape(text)}</td>'
    )


def _cell_heat(
    text: str,
    ratio: float,
    *,
    bold: bool = False,
    zero_bg: str | None = None,
    vivid: bool = False,
) -> str:
    """Heat cell; optional zero_bg keeps rollup rows a continuous light-blue band."""
    if ratio <= 0 and zero_bg:
        bg = zero_bg
        fg = _INK
    else:
        bg = _sev_bg(ratio, vivid=vivid)
        fg = _sev_fg(ratio, vivid=vivid)
    weight = "700" if bold else "400"
    return (
        f'<td style="padding:3px 5px;background:{bg};color:{fg};font-weight:{weight};'
        f'font-size:11px;text-align:center;border:1px solid #111;'
        f'font-variant-numeric:tabular-nums;">{escape(text)}</td>'
    )


def _td_heat(
    text: str,
    ratio: float,
    *,
    align: str = "right",
    bold: bool = False,
    zero_bg: str = "#ffffff",
    padding: str = "5px 10px",
    font_size: str = "12px",
    vivid: bool = False,
) -> str:
    """Outlook-safe heat cell — bgcolor attribute plus inline background."""
    if ratio <= 0:
        bg = zero_bg
        fg = _INK
    else:
        bg = _sev_bg(ratio, vivid=vivid)
        fg = _sev_fg(ratio, vivid=vivid)
    weight = "700" if bold else "400"
    return (
        f'<td bgcolor="{bg}" style="padding:{padding};background:{bg};color:{fg};'
        f'font-weight:{weight};font-size:{font_size};text-align:{align};border:{_BORDER};'
        f'font-variant-numeric:tabular-nums;">{escape(text)}</td>'
    )


def _td_plain(
    text: str,
    *,
    bg: str = "#ffffff",
    align: str = "left",
    bold: bool = False,
    color: str = _INK,
    padding: str = "5px 10px",
    font_size: str = "12px",
) -> str:
    weight = "700" if bold else "400"
    return (
        f'<td bgcolor="{bg}" style="padding:{padding};background:{bg};color:{color};'
        f'font-weight:{weight};font-size:{font_size};text-align:{align};border:{_BORDER};">'
        f"{escape(text)}</td>"
    )


def _metric_cells_v2(
    sales: int,
    stats: dict[str, Any],
    *,
    bold: bool = False,
    findings: dict[str, Any] | None = None,
    plain_bg: str = "#ffffff",
    zero_heat_bg: str | None = None,
    vivid: bool = False,
) -> str:
    eligible = int(stats.get("conversion_eligible") or 0)
    wrong = int(stats.get("product_wrong") or 0)
    mc_pct = round(100.0 * wrong / eligible) if eligible else 0
    cells = (
        _cell_plain(f"{sales:,}", bold=bold, bg=plain_bg)
        + _cell_plain(f"{eligible:,}", bold=bold, bg=plain_bg)
    )
    cells += _cell_heat(
        _manual_conversion_pct(wrong, eligible),
        mc_pct / 100.0,
        bold=bold,
        zero_bg=zero_heat_bg,
        vivid=vivid,
    )
    for _header, _label, key in ISSUE_TALLY_SPEC:
        if key != CONTRACT_CANCELED_KEY:
            count = int(stats.get(key) or 0)
            ratio = (count / sales) if sales else 0
            cells += _cell_heat(
                f"{count:,}", ratio, bold=bold, zero_bg=zero_heat_bg, vivid=vivid
            )
        if key == MISSING_RECORDING_KEY:
            dpct = _data_pct(sales, stats)
            cells += _cell_heat(
                f"{dpct}%", dpct / 100.0, bold=bold, zero_bg=zero_heat_bg, vivid=vivid
            )
        if key == CONTRACT_CANCELED_KEY:
            cpct_display = _cancel_pct_display(sales, stats, findings)
            try:
                cpct_num = int(str(cpct_display).rstrip("%"))
            except ValueError:
                cpct_num = 0
            cells += _cell_heat(
                cpct_display,
                cpct_num / 100.0,
                bold=bold,
                zero_bg=zero_heat_bg,
                vivid=vivid,
            )
    return cells


def _metric_cells_rollup_v2(
    sales: int,
    stats: dict[str, Any],
    *,
    findings: dict[str, Any] | None = None,
) -> str:
    """Team/Total rollup metrics: solid navy bar across all metric columns."""
    return _metric_cells(
        sales, stats, bg=_NAVY, bold=True, color="#fff", findings=findings
    )

def _team_matrix_v2(findings: dict[str, Any]) -> str:
    """Navy Team/Agents + light-blue/heat rollup metrics; agent sub-rows with heat."""
    headers = EMAIL_TABLE_HEADERS
    border = "1px solid #111"
    head = (
        "<tr>"
        + "".join(
            f'<td style="padding:5px 6px;background:{_NAVY};color:#fff;font-weight:700;'
            f'font-size:11px;text-align:center;border:{border};">{escape(h)}</td>'
            for h in headers
        )
        + "</tr>"
    )
    stats = findings.get("team_stats") or {}
    team_order = [
        code
        for code in sorted(stats, key=lambda c: (-int((stats.get(c) or {}).get("sales") or 0), c))
        if int((stats.get(code) or {}).get("sales") or 0) > 0
    ]
    body = ""
    for team in team_order:
        s = stats.get(team) or _empty_stats()
        sales = int(s.get("sales") or 0)
        # Navy on Team/Agents only; light-blue + heat across metric columns.
        body += (
            "<tr>"
            + _text_cell(team, bg=_NAVY, bold=True, color="#fff")
            + _text_cell("-", bg=_NAVY, bold=True, color="#fff")
            + _metric_cells_rollup_v2(sales, s, findings=findings)
            + "</tr>"
        )
        agents = s.get("agents") or {}
        ordered = sorted(
            agents.items(),
            key=lambda item: (-int(item[1].get("sales") or 0), item[0]),
        )
        for i, (name, a) in enumerate(ordered):
            row_bg = _AGENT_ROW_A if i % 2 == 0 else _AGENT_ROW_B
            a_sales = int(a.get("sales") or 0)
            body += (
                "<tr>"
                + _text_cell(team, bg=row_bg, bold=True)
                + _text_cell(name, bg=row_bg, align="left")
                + _metric_cells_v2(
                    a_sales,
                    a,
                    bold=False,
                    findings=findings,
                    plain_bg=row_bg,
                    zero_heat_bg=row_bg,
                )
                + "</tr>"
            )
    scanned = int(findings.get("scanned") or 0)
    total_stats = _empty_stats()
    counts = findings.get("issue_counts") or {}
    for _header, label, key in ISSUE_TALLY_SPEC:
        total_stats[key] = int(counts.get(label) or 0)
    total_stats["data_issues"] = int(findings.get("data_issues") or 0)
    total_stats["conversion_eligible"] = int(findings.get("conversion_eligible") or 0)
    body += (
        "<tr>"
        + _text_cell("Total", bg=_NAVY, bold=True, color="#fff")
        + _text_cell("-", bg=_NAVY, color="#fff")
        + _metric_cells_rollup_v2(scanned, total_stats, findings=findings)
        + "</tr>"
    )
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;border:{border};margin:0 0 18px;">'
        + head + body + "</table>"
    )


def _issue_bar_row(label: str, count: int, max_count: int, border: str) -> str:
    track_px = 200
    ratio = (count / max_count) if max_count else 0
    fill_px = max(2, round(ratio * track_px)) if count else 0
    rest_px = track_px - fill_px
    fill_cell = (
        f'<td width="{fill_px}" style="background:{_sev_bg(ratio)};height:10px;'
        f'line-height:10px;font-size:0;">&nbsp;</td>'
        if fill_px
        else ""
    )
    bar = (
        f'<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:{track_px}px;">'
        f"<tr>{fill_cell}"
        f'<td width="{rest_px}" style="background:#e5e7eb;height:10px;'
        f'line-height:10px;font-size:0;">&nbsp;</td></tr></table>'
    )
    return (
        "<tr>"
        f'<td style="padding:5px 8px;font-size:11px;color:{_INK};border:{border};'
        f'white-space:nowrap;">{escape(label)}</td>'
        f'<td style="padding:5px 8px;border:{border};">{bar}</td>'
        f'<td style="padding:5px 8px;font-size:11px;font-weight:700;color:{_INK};'
        f'text-align:right;font-variant-numeric:tabular-nums;border:{border};">{count:,}</td>'
        "</tr>"
    )


def _issue_bar_chart_v2(findings: dict[str, Any]) -> str:
    counts = findings.get("issue_counts") or {}
    items = [(header, int(counts.get(label) or 0)) for header, label, _key in ISSUE_TALLY_SPEC]
    items.sort(key=lambda t: -t[1])
    max_count = max((c for _l, c in items), default=0)
    border = "1px solid #111"
    rows = "".join(_issue_bar_row(label, count, max_count, border) for label, count in items)
    return (
        f'<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%;'
        f'border:{border};margin:0 0 18px;">{rows}</table>'
    )


def _top_summary_v2(findings: dict[str, Any]) -> str:
    scanned = int(findings.get("scanned") or 0)
    eligible = int(findings.get("conversion_eligible") or 0)
    wrong = int((findings.get("issue_counts") or {}).get("Product wrong") or 0)
    n_issues = len(findings.get("problem_rows") or [])
    mc_pct = round(100.0 * wrong / eligible) if eligible else 0
    issues_pct = _pct(n_issues, scanned)
    border = "1px solid #111"
    head = (
        "<tr>"
        f'<td style="padding:6px 10px;background:{_NAVY};color:#fff;font-weight:700;'
        f'font-size:11px;text-align:left;border:{border};">Metric</td>'
        f'<td style="padding:6px 10px;background:{_NAVY};color:#fff;font-weight:700;'
        f'font-size:11px;text-align:right;border:{border};">Value</td>'
        "</tr>"
    )
    mc_bg, mc_fg, mc_label = _status_for_pct(mc_pct)
    issues_bg, issues_fg, issues_label = _status_for_pct(issues_pct)
    missing_recording = int((findings.get("issue_counts") or {}).get("Missing recording") or 0)
    mr_pct = _pct(missing_recording, scanned)
    mr_bg, mr_fg, mr_label = _status_for_pct(mr_pct)
    items = [
        ("Total Sales", f"{scanned:,}", None),
        (
            "Missing Recording",
            f"{missing_recording:,} ({mr_pct}%) {_chip(mr_label, mr_bg, mr_fg)}",
            None,
        ),
        (
            "Manual Conversion Rate",
            f"{_manual_conversion_pct(wrong, eligible)} {_chip(mc_label, mc_bg, mc_fg)}",
            None,
        ),
        *[
            (header, val, None)
            for header, val in _issue_summary_items(findings)
            if header != "Miss Recording"
        ],
        (
            "Policies w/ issues",
            f"{n_issues:,} ({issues_pct}%) {_chip(issues_label, issues_bg, issues_fg)}",
            None,
        ),
    ]
    rows = ""
    for i, (lab, val, _unused) in enumerate(items):
        label_bg = "#e5e7eb"
        value_bg = "#f3f4f6" if i % 2 == 1 else "#ffffff"
        rows += (
            "<tr>"
            f'<td style="padding:5px 10px;background:{label_bg};color:{_INK};font-size:12px;'
            f'text-align:left;border:{border};font-weight:600;">{escape(lab)}</td>'
            f'<td style="padding:5px 10px;background:{value_bg};color:{_INK};font-size:12px;'
            f'text-align:right;font-variant-numeric:tabular-nums;border:{border};">{val}</td>'
            "</tr>"
        )
    return (
        f'<table cellpadding="0" cellspacing="0" '
        f'style="margin:0 0 18px;border-collapse:collapse;min-width:300px;width:100%;">{head}{rows}</table>'
    )


def _priority_manual_fixes_panel_v2(findings: dict[str, Any]) -> str:
    border = "1px solid #111"
    items = _priority_manual_fixes_items(findings)
    max_count = max((c for _l, c, _f in items), default=0)
    blocks = ""
    for label, count, fix_text in items:
        ratio = (count / max_count) if max_count else 0
        accent = _sev_bg(ratio) if count else "#d1d5db"
        dim = "opacity:.6;" if count == 0 else ""
        blocks += (
            f'<div style="padding:10px 12px;background:#ffffff;border-left:5px solid {accent};'
            f'margin:0 0 8px;border-top:{border};border-right:{border};border-bottom:{border};{dim}">'
            f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">'
            f"<tr>"
            f'<td style="font-size:12px;font-weight:700;color:{_INK};">{escape(label)}</td>'
            f'<td style="font-size:20px;font-weight:700;color:{_NAVY};text-align:right;'
            f'font-variant-numeric:tabular-nums;">{count:,}</td>'
            f"</tr></table>"
            f'<div style="font-size:11px;color:#4b5563;margin-top:6px;line-height:1.4;">'
            f"{escape(fix_text)}</div>"
            f"</div>"
        )
    return (
        f'<div style="margin:0 0 18px;">'
        f'<div style="font-size:13px;font-weight:700;color:{_NAVY};margin:0 0 10px;">'
        f"Priority manual fixes</div>"
        f"{blocks}"
        f"</div>"
    )


def _summary_row_v2(findings: dict[str, Any]) -> str:
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;margin:0 0 18px;">'
        f"<tr>"
        f'<td width="42%" valign="top" style="padding-right:12px;">{_top_summary_v2(findings)}</td>'
        f'<td width="58%" valign="top" style="padding-left:4px;">'
        f"{_priority_manual_fixes_panel_v2(findings)}"
        f"</td>"
        f"</tr></table>"
    )


def _checklist_run_totals(findings: dict[str, Any]) -> dict[str, int]:
    """Run-wide checklist failure counts (sum of team buckets)."""
    stats = findings.get("team_stats") or {}
    teams = [
        code
        for code in stats
        if int((stats.get(code) or {}).get("sales") or 0) > 0
    ]
    out: dict[str, int] = {}
    for comp in CHECKLIST_COMPONENTS:
        out[comp["key"]] = sum(
            int((stats.get(team) or {}).get(comp["key"]) or 0) for team in teams
        )
    return out


def _checklist_email_description(label: str) -> str:
    if label in TEAM_TABLE_DESCRIPTIONS:
        return TEAM_TABLE_DESCRIPTIONS[label]
    for comp in checklist_email_components():
        if comp["email_header"] == label:
            return str(comp.get("email_description") or "")
    return ""


def _contract_status_kpi_html(findings: dict[str, Any]) -> str:
    counts = findings.get("contract_status_counts") or {}
    if not counts:
        return ""
    parts = [
        f"{status} {n:,}"
        for status, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return (
        f'<div style="font-size:11px;color:#4b5563;margin-top:8px;line-height:1.5;">'
        f'{escape(" · ".join(parts))}'
        f"</div>"
    )


def _checklist_failure_items(
    findings: dict[str, Any],
) -> list[tuple[str, str, int]]:
    """Failing email-visible checklist components: (number, label, count), highest first."""
    totals = _checklist_run_totals(findings)
    ranked: list[tuple[str, str, int]] = []
    for comp in checklist_email_components():
        if comp["key"] == "pricing":
            continue
        count = int(totals.get(comp["key"]) or 0)
        if count > 0:
            ranked.append((str(comp["n"]), str(comp["email_header"]), count))
    ranked.sort(key=lambda item: (-item[2], item[0]))
    return ranked


PRICING_PLACEHOLDER_TAG = "Not scanned"


def _checklist_failure_snapshot_rows(
    findings: dict[str, Any],
) -> list[tuple[str, str, int | None, bool]]:
    """Snapshot rows (n, label, count, is_placeholder) in the same order as the team table.

    Invalid Price shows "Not scanned" when pricing never ran this run.
    """
    stats = findings.get("team_stats") or {}
    teams = [t for t in stats if int((stats.get(t) or {}).get("sales") or 0) > 0]
    rows: list[tuple[str, str, int | None, bool]] = []
    for i, (header, key, _group) in enumerate(TEAM_TABLE_COLUMNS, start=1):
        count = sum(int((stats.get(t) or {}).get(key) or 0) for t in teams)
        if key == "pricing" and count == 0 and not findings.get("pricing_checked"):
            rows.append((str(i), header, None, True))
        else:
            rows.append((str(i), header, count, False))
    return rows


# Left-edge / bar colors for the two product rows (no checklist color group).
_PRODUCT_ROW_COLORS: dict[str, str] = {
    "Correct Product": "#15803d",
    "Incorrect Product": "#64748b",
}


def _share_bar(pct: int, color: str, width: int = 220) -> str:
    """Outlook-safe horizontal bar: table cells with background color."""
    filled = max(1, round(width * pct / 100)) if pct else 0
    cells = ""
    if filled:
        cells += (
            f'<td width="{filled}" height="8" style="background:{color};'
            f'font-size:0;line-height:0;">&nbsp;</td>'
        )
    if width - filled:
        cells += (
            f'<td width="{width - filled}" height="8" style="background:#f1f3f5;'
            f'font-size:0;line-height:0;">&nbsp;</td>'
        )
    return f'<table width="{width}" cellpadding="0" cellspacing="0"><tr>{cells}</tr></table>'


# 2x2 grid of group blocks, read left to right in team-table order (10/22).
_FAILURE_GRID: tuple[tuple[str, str], ...] = (("", "red"), ("orange", "yellow"))


def _checklist_failure_snapshot_panel(findings: dict[str, Any]) -> str:
    """Run-wide counts as compact group blocks in two columns."""
    snapshot_rows = _checklist_failure_snapshot_rows(findings)
    if not snapshot_rows:
        return ""
    scanned = int(findings.get("scanned") or 0)
    font = f"font-family:{_FONT};"
    line = "1px solid #e5e7eb"
    muted = "#6b7280"

    by_group: dict[str, list[tuple[str, int | None, bool]]] = {}
    for _n, label, count, is_placeholder in snapshot_rows:
        group = TEAM_TABLE_GROUP_BY_HEADER.get(label, "")
        by_group.setdefault(group, []).append((label, count, is_placeholder))

    def block(group: str) -> str:
        items = by_group.get(group) or []
        if not items:
            return ""
        rows = (
            f'<tr><td colspan="4" style="{font}padding:0 0 4px;font-size:10px;font-weight:700;'
            f'color:{muted};letter-spacing:.1em;">{escape(TEAM_GROUP_LABELS.get(group, ""))}</td></tr>'
        )
        for label, count, is_placeholder in items:
            if group in TEAM_GROUP_COLORS:
                edge = TEAM_GROUP_COLORS[group][0]
            else:
                edge = _PRODUCT_ROW_COLORS.get(label, _NAVY)
            row_bg = {
                "Correct Product": f"background:{_CORRECT_TINT};",
                "Incorrect Product": f"background:{_INCORRECT_TINT};",
            }.get(label, "")
            desc = _checklist_email_description(label)
            if is_placeholder:
                count_html = (
                    f'<span style="font-size:11px;font-weight:400;font-style:italic;color:{muted};">'
                    f"{escape(PRICING_PLACEHOLDER_TAG)}</span>"
                )
                bar_html = f'<span style="font-size:11px;color:{muted};">—</span>'
            else:
                n = int(count or 0)
                pct = round(100.0 * n / scanned) if scanned else 0
                count_html = f"{n:,}"
                bar_html = (
                    f'<table cellpadding="0" cellspacing="0"><tr><td>{_share_bar(pct, edge, 80)}</td>'
                    f'<td width="34" align="right" style="{font}font-size:11px;font-weight:600;'
                    f'color:{muted};">{pct}%</td></tr></table>'
                )
            rows += (
                "<tr>"
                f'<td width="3" style="background:{edge};font-size:0;line-height:0;">&nbsp;</td>'
                f'<td style="{font}{row_bg}padding:5px 8px;border-bottom:{line};">'
                f'<div style="{font}font-size:13px;font-weight:600;color:{_INK};">{escape(label)}</div>'
                f'<div style="{font}font-size:11px;color:{muted};line-height:1.3;">{escape(desc)}</div></td>'
                f'<td width="40" align="right" style="{font}{row_bg}padding:5px 8px;border-bottom:{line};'
                f'font-size:15px;font-weight:700;color:{_INK};">{count_html}</td>'
                f'<td width="118" style="{row_bg}padding:5px 0;border-bottom:{line};">{bar_html}</td>'
                "</tr>"
            )
        return f'<table width="100%" cellpadding="0" cellspacing="0">{rows}</table>'

    grid = ""
    for i, (left, right) in enumerate(_FAILURE_GRID):
        pad_top = "0" if i == 0 else "14px"
        grid += (
            "<tr>"
            f'<td width="50%" valign="top" style="padding:{pad_top} 10px 0 0;">{block(left)}</td>'
            f'<td width="50%" valign="top" style="padding:{pad_top} 0 0 10px;">{block(right)}</td>'
            "</tr>"
        )
    return (
        f'<div style="margin:0 0 22px;">'
        f'<div style="{font}font-size:13px;font-weight:700;color:{_NAVY};margin:0 0 8px;">'
        f'Checklist failures by type <span style="font-weight:400;font-size:12px;color:{muted};">'
        f"&nbsp;·&nbsp; share of all sales</span></div>"
        f'<table width="100%" cellpadding="0" cellspacing="0">{grid}</table></div>'
    )


def _checklist_headline_table(findings: dict[str, Any]) -> str:
    scanned = int(findings.get("scanned") or 0)
    n_issues = len(findings.get("problem_rows") or [])
    issues_pct = round(100.0 * n_issues / scanned) if scanned else 0
    border = "1px solid #111"
    items = [
        ("Total Sales", f"{scanned:,}"),
        ("Policies w/ issues", f"{n_issues:,} ({issues_pct}%)"),
    ]
    rows = ""
    for i, (lab, val) in enumerate(items):
        label_bg = "#e5e7eb"
        value_bg = "#f3f4f6" if i % 2 == 1 else "#ffffff"
        rows += (
            "<tr>"
            f'<td style="padding:5px 10px;background:{label_bg};color:{_INK};font-size:12px;'
            f'text-align:left;border:{border};font-weight:600;">{escape(lab)}</td>'
            f'<td style="padding:5px 10px;background:{value_bg};color:{_INK};font-size:12px;'
            f'text-align:right;font-variant-numeric:tabular-nums;border:{border};">{escape(val)}</td>'
            "</tr>"
        )
    return (
        f'<table cellpadding="0" cellspacing="0" '
        f'style="margin:0 0 18px;border-collapse:collapse;min-width:280px;">'
        f"<tr>"
        f'<td style="padding:6px 10px;background:{_NAVY};color:#fff;font-weight:700;'
        f'font-size:11px;border:{border};">Metric</td>'
        f'<td style="padding:6px 10px;background:{_NAVY};color:#fff;font-weight:700;'
        f'font-size:11px;text-align:right;border:{border};">Value</td>'
        f"</tr>{rows}</table>"
    )


def _checklist_metric_cells_heat(
    sales: int,
    stats: dict[str, Any],
    *,
    bold: bool = False,
    zero_bg: str = "#ffffff",
    total_row: bool = False,
) -> str:
    """Issues % + 9 checklist columns with soft heat ramp (count / sales)."""
    issues = int(stats.get("issues") or 0)
    issue_ratio = (issues / sales) if sales else 0
    zero = _NAVY if total_row else zero_bg
    fg = "#fff" if total_row else _INK
    cells = _cell_heat(
        _issues_pct(sales, stats),
        issue_ratio,
        bold=bold,
        zero_bg=zero,
    )
    if total_row:
        # Re-stamp Issues % on navy when zero issues
        if issue_ratio <= 0:
            cells = _text_cell(_issues_pct(sales, stats), bg=_NAVY, bold=bold, color=fg)
    for comp in CHECKLIST_COMPONENTS:
        count = int(stats.get(comp["key"]) or 0)
        ratio = (count / sales) if sales else 0
        if total_row and count <= 0:
            cells += _text_cell(f"{count:,}", bg=_NAVY, bold=bold, color=fg)
        else:
            cells += _cell_heat(
                f"{count:,}",
                ratio,
                bold=bold,
                zero_bg=zero,
            )
    return cells


def _checklist_metric_cells_plain(
    sales: int,
    stats: dict[str, Any],
    *,
    bold: bool = False,
    row_bg: str = "#ffffff",
) -> str:
    """Team-table columns (TEAM_TABLE_COLUMNS) on a flat row background."""
    cells = ""
    for _header, key, _group in TEAM_TABLE_COLUMNS:
        count = int(stats.get(key) or 0)
        cells += _text_cell(f"{count:,}", bg=row_bg, bold=bold)
    return cells


def _checklist_metric_cells_navy(
    sales: int,
    stats: dict[str, Any],
    *,
    bold: bool = True,
) -> str:
    """Team-table columns (TEAM_TABLE_COLUMNS) on solid navy — team rollup rows."""
    cells = ""
    for _header, key, _group in TEAM_TABLE_COLUMNS:
        count = int(stats.get(key) or 0)
        cells += _text_cell(f"{count:,}", bg=_NAVY, bold=bold, color="#fff")
    return cells


# Team table color groups (10/22): header color, header text, column tint.
TEAM_GROUP_COLORS: dict[str, tuple[str, str, str]] = {
    "red": ("#b91c1c", "#ffffff", "#fecaca"),
    "orange": ("#fb923c", _INK, "#ffe8cc"),
    "yellow": ("#fde047", _INK, "#fefce8"),
}


# Team table short column names + group label row (10/22 design).
TEAM_TABLE_SHORT_HEADERS: dict[str, str] = {
    "Correct Product": "Correct",
    "Incorrect Product": "Incorrect",
    "Invalid Price": "Price",
    "Missing Recap": "Recap",
    "Incorrect First Payment Date": "1st Pmt Date",
    "Invalid Email": "Email",
    "Invalid Address": "Address",
    "Mileage Ends in 000": "Ends 000",
}
TEAM_GROUP_LABELS: dict[str, str] = {
    "": "PRODUCT",
    "red": "PROCESS",
    "orange": "CUSTOMER DATA",
    "yellow": "MILEAGE",
}
_TEAM_LINE = "#e5e7eb"
_TEAM_MUTED = "#6b7280"
_TEAM_FAINT = "#c4c9d2"
_TEAM_TOTAL_BG = "#f3f5f8"
_TEAM_GREEN = "#15803d"
_CORRECT_TINT = "#dcfce7"
_INCORRECT_TINT = "#e8ecf1"


def _team_display_order(stats: dict[str, Any]) -> list[str]:
    """Teams with sales, biggest first; '(unmatched)' always last."""
    teams = [t for t in stats if int((stats.get(t) or {}).get("sales") or 0) > 0]
    return sorted(teams, key=lambda t: (t == "(unmatched)", -int(stats[t].get("sales") or 0), t))


def _team_matrix_checklist(findings: dict[str, Any]) -> str:
    font = f"font-family:{_FONT};"
    stats = findings.get("team_stats") or {}
    team_order = _team_display_order(stats)

    def tint(group: str, key: str = "") -> str:
        if key == "product_correct":
            return _CORRECT_TINT
        if key == "product":
            return _INCORRECT_TINT
        return TEAM_GROUP_COLORS[group][2] if group in TEAM_GROUP_COLORS else ""

    # Row 1: group labels spanning their columns
    group_row = '<td colspan="2"></td>'
    i = 0
    while i < len(TEAM_TABLE_COLUMNS):
        group = TEAM_TABLE_COLUMNS[i][2]
        span = 1
        while i + span < len(TEAM_TABLE_COLUMNS) and TEAM_TABLE_COLUMNS[i + span][2] == group:
            span += 1
        if group in TEAM_GROUP_COLORS:
            bg, fg, _t = TEAM_GROUP_COLORS[group]
        else:
            bg, fg = "#eef1f5", _NAVY
        group_row += (
            f'<td colspan="{span}" align="center" style="{font}background:{bg};color:{fg};'
            f'font-size:10px;font-weight:700;letter-spacing:.1em;padding:5px 4px;'
            f'border-left:2px solid #fff;">{escape(TEAM_GROUP_LABELS.get(group, ""))}</td>'
        )
        i += span

    # Row 2: column names
    head_cell = (
        f'{font}padding:8px 8px;font-size:11px;font-weight:700;color:#374151;'
        f"border-bottom:2px solid {_NAVY};"
    )
    head_row = (
        f'<td align="left" style="{head_cell}">Team</td>'
        f'<td align="right" style="{head_cell}">Sales</td>'
    )
    for header, key, group in TEAM_TABLE_COLUMNS:
        bg = f"background:{tint(group, key)};" if tint(group, key) else ""
        head_row += (
            f'<td align="right" style="{head_cell}{bg}">'
            f"{escape(TEAM_TABLE_SHORT_HEADERS.get(header, header))}</td>"
        )

    # Team rows
    body = ""
    for team in team_order:
        s = stats.get(team) or _empty_stats()
        sales = int(s.get("sales") or 0)
        unmatched = team == "(unmatched)"
        name_style = (
            f"font-style:italic;font-weight:400;color:{_TEAM_MUTED};"
            if unmatched
            else f"font-weight:700;color:{_INK};"
        )
        cell = f"{font}padding:8px 8px;border-bottom:1px solid {_TEAM_LINE};font-size:13px;"
        body += (
            f'<tr><td style="{cell}{name_style}">{escape(team)}</td>'
            f'<td align="right" style="{cell}font-weight:600;color:{_INK};">{sales:,}</td>'
        )
        for _header, key, group in TEAM_TABLE_COLUMNS:
            n = int(s.get(key) or 0)
            bg = f"background:{tint(group, key)};" if tint(group, key) else ""
            if n == 0:
                body += f'<td align="right" style="{cell}{bg}color:{_TEAM_FAINT};">–</td>'
            else:
                color = _TEAM_GREEN if key == "product_correct" else _INK
                body += f'<td align="right" style="{cell}{bg}color:{color};">{n:,}</td>'
        body += "</tr>"

    # Total row
    scanned = int(findings.get("scanned") or 0)
    tcell = (
        f"{font}padding:9px 8px;background:{_TEAM_TOTAL_BG};border-top:2px solid {_NAVY};"
        f"font-size:13px;font-weight:700;color:{_NAVY};"
    )
    total_row = f'<td style="{tcell}">Total</td><td align="right" style="{tcell}">{scanned:,}</td>'
    for _header, key, _group in TEAM_TABLE_COLUMNS:
        total = sum(int((stats.get(team) or {}).get(key) or 0) for team in team_order)
        total_row += f'<td align="right" style="{tcell}">{total:,}</td>'

    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;margin:0 0 4px;">'
        f"<tr>{group_row}</tr><tr>{head_row}</tr>{body}<tr>{total_row}</tr></table>"
    )


def checklist_agent_tally_rows(findings: dict[str, Any]) -> list[dict[str, Any]]:
    stats = findings.get("team_stats") or {}
    rows: list[dict[str, Any]] = []
    for team in _ordered_teams(findings):
        agents = (stats.get(team) or {}).get("agents") or {}
        for name, a in sorted(agents.items(), key=lambda item: (-int(item[1].get("sales") or 0), item[0])):
            rec = _checklist_tally_dict(a)
            rec["Team"] = team
            rec["Agent Code"] = name
            rows.append(rec)
    return rows


def _checklist_pro_section_title(title: str) -> str:
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 8px;">'
        f'<tr><td style="font-size:13px;font-weight:700;color:{_NAVY};">{escape(title)}</td></tr>'
        f"</table>"
    )


def _checklist_pro_header(
    when: datetime,
    block_title: str,
    block_subtitle: str,
    stamp: str,
) -> str:
    meta = f"{block_title} · {block_subtitle} · 9-item checklist"
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0">'
        f"<tr>"
        f'<td bgcolor="{_NAVY}" style="background:{_NAVY};padding:20px 24px;">'
        f'<table width="100%" cellpadding="0" cellspacing="0">'
        f"<tr>"
        f'<td style="font-size:18px;font-weight:700;color:#ffffff;line-height:1.3;">'
        f"{escape(EMAIL_REPORT_TITLE)}</td>"
        f"</tr>"
        f"<tr>"
        f'<td style="font-size:12px;color:#ffffff;font-weight:600;padding-top:8px;line-height:1.4;">'
        f"{escape(meta)}</td>"
        f"</tr>"
        f"<tr>"
        f'<td style="font-size:11px;color:{_LABEL};padding-top:6px;">{escape(stamp)}</td>'
        f"</tr>"
        f"</table>"
        f"</td>"
        f"</tr>"
        f"</table>"
    )


def _checklist_kpi_strip(findings: dict[str, Any]) -> str:
    scanned = int(findings.get("scanned") or 0)
    n_issues = len(findings.get("problem_rows") or [])
    issues_pct = round(100.0 * n_issues / scanned) if scanned else 0
    status_html = _contract_status_kpi_html(findings)
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">'
        f"<tr>"
        f'<td width="50%" bgcolor="#e5e7eb" '
        f'style="width:50%;padding:16px 14px;background:#e5e7eb;border:{_BORDER};'
        f'vertical-align:top;">'
        f'<div style="font-size:11px;font-weight:600;color:#4b5563;">Total Sales</div>'
        f'<div style="font-size:28px;font-weight:700;color:{_NAVY};margin-top:6px;'
        f'font-variant-numeric:tabular-nums;">{scanned:,}</div>'
        f"{status_html}"
        f"</td>"
        f'<td width="50%" bgcolor="#ffffff" '
        f'style="width:50%;padding:16px 14px;background:#ffffff;border:{_BORDER};'
        f'vertical-align:top;">'
        f'<div style="font-size:11px;font-weight:600;color:#4b5563;">Policies w/ issues</div>'
        f'<div style="font-size:28px;font-weight:700;color:{_NAVY};margin-top:6px;'
        f'font-variant-numeric:tabular-nums;">{n_issues:,} ({issues_pct}%)</div>'
        f"</td>"
        f"</tr>"
        f"</table>"
    )


def _checklist_top_finding_callout(findings: dict[str, Any]) -> str:
    items = _checklist_failure_items(findings)
    if not items:
        return ""
    _n, label, count = items[0]
    scanned = int(findings.get("scanned") or 0)
    pct = round(100.0 * count / scanned) if scanned else 0
    text = f"{label} affects {count:,} policies ({pct}% of sales)."
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;">'
        f"<tr>"
        f'<td bgcolor="#f3f4f6" style="padding:10px 12px;background:#f3f4f6;border:{_BORDER};'
        f'border-left:4px solid {_NAVY};font-size:12px;color:{_INK};line-height:1.45;">'
        f"{escape(text)}"
        f"</td>"
        f"</tr>"
        f"</table>"
    )


def _checklist_failure_snapshot_panel_pro(findings: dict[str, Any]) -> str:
    snapshot_rows = _checklist_failure_snapshot_rows(findings)
    if not snapshot_rows:
        return ""
    scanned = int(findings.get("scanned") or 0)
    head = (
        "<tr>"
        + _td_plain("Issue type", bg=_NAVY, color="#fff", bold=True, font_size="11px")
        + _td_plain("Description", bg=_NAVY, color="#fff", bold=True, font_size="11px")
        + _td_plain("Policies", bg=_NAVY, color="#fff", bold=True, align="right", font_size="11px")
        + _td_plain("%", bg=_NAVY, color="#fff", bold=True, align="right", font_size="11px")
        + "</tr>"
    )
    rows = ""
    for i, (_n, label, count, is_placeholder) in enumerate(snapshot_rows):
        val_bg = "#ffffff" if i % 2 == 0 else "#f3f4f6"
        desc = _checklist_email_description(label)
        if is_placeholder:
            rows += (
                "<tr>"
                + _td_plain(label, bg="#e5e7eb", bold=True)
                + _td_plain(desc, bg=val_bg, color="#4b5563")
                + _td_plain(
                    PRICING_PLACEHOLDER_TAG,
                    bg=val_bg,
                    align="right",
                    color="#6b7280",
                )
                + _td_plain("—", bg=val_bg, align="right", color="#6b7280")
                + "</tr>"
            )
            continue
        assert count is not None
        pct = round(100.0 * count / scanned) if scanned else 0
        rows += (
            "<tr>"
            + _td_plain(label, bg="#e5e7eb", bold=True)
            + _td_plain(desc, bg=val_bg, color="#4b5563")
            + _td_plain(f"{count:,}", bg=val_bg, align="right")
            + _td_plain(f"{pct}%", bg=val_bg, align="right")
            + "</tr>"
        )
    return (
        _checklist_pro_section_title("Checklist failures by type")
        + f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;border:{_BORDER};">'
        f"{head}{rows}</table>"
    )


def _team_matrix_checklist_agents(findings: dict[str, Any]) -> str:
    """Nested Team rollup + agent sub-rows with 7 email-visible checklist columns."""
    headers = CHECKLIST_AGENT_TALLY_HEADERS
    head = (
        "<tr>"
        + "".join(
            f'<td style="padding:5px 6px;background:{_NAVY};color:#fff;font-weight:700;'
            f'font-size:11px;text-align:center;border:{_BORDER};">{escape(h)}</td>'
            for h in headers
        )
        + "</tr>"
    )
    stats = findings.get("team_stats") or {}
    team_order = [
        code
        for code in sorted(stats, key=lambda c: (-int((stats.get(c) or {}).get("sales") or 0), c))
        if int((stats.get(code) or {}).get("sales") or 0) > 0
    ]
    body = ""
    for team in team_order:
        s = stats.get(team) or _empty_stats()
        sales = int(s.get("sales") or 0)
        body += (
            "<tr>"
            + _text_cell(team, bg=_NAVY, bold=True, color="#fff")
            + _text_cell("-", bg=_NAVY, bold=True, color="#fff")
            + _text_cell(f"{sales:,}", bg=_NAVY, bold=True, color="#fff")
            + _checklist_metric_cells_navy(sales, s, bold=True)
            + "</tr>"
        )
        agents = s.get("agents") or {}
        ordered = sorted(
            agents.items(),
            key=lambda item: (-int(item[1].get("sales") or 0), item[0]),
        )
        for i, (name, a) in enumerate(ordered):
            row_bg = _AGENT_ROW_A if i % 2 == 0 else _AGENT_ROW_B
            a_sales = int(a.get("sales") or 0)
            body += (
                "<tr>"
                + _text_cell(team, bg=row_bg, bold=True)
                + _text_cell(name, bg=row_bg, align="left")
                + _cell_plain(f"{a_sales:,}", bold=False, bg=row_bg)
                + _checklist_metric_cells_plain(
                    a_sales,
                    a,
                    bold=False,
                    row_bg=row_bg,
                )
                + "</tr>"
            )
    scanned = int(findings.get("scanned") or 0)
    total_stats = _empty_stats()
    counts = findings.get("issue_counts") or {}
    for _header, label, key in ISSUE_TALLY_SPEC:
        total_stats[key] = int(counts.get(label) or 0)
    total_stats["issues"] = sum(
        int((stats.get(team) or {}).get("issues") or 0) for team in team_order
    )
    for _header, key, _group in TEAM_TABLE_COLUMNS:
        total_stats[key] = sum(
            int((stats.get(team) or {}).get(key) or 0) for team in team_order
        )
    body += (
        "<tr>"
        + _text_cell("Total", bg=_NAVY, bold=True, color="#fff")
        + _text_cell("-", bg=_NAVY, bold=True, color="#fff")
        + _text_cell(f"{scanned:,}", bg=_NAVY, bold=True, color="#fff")
        + _checklist_metric_cells_navy(scanned, total_stats, bold=True)
        + "</tr>"
    )
    return (
        _checklist_pro_section_title("TEAMS + AGENTS")
        + f'<table width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;border:{_BORDER};">'
        f"{head}{body}</table>"
    )


def _checklist_pro_footer(n_issues: int) -> str:
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" style="margin:16px 0 0;">'
        f'<tr><td style="font-size:12px;color:#4b5563;line-height:1.5;">'
        f"Problem policies: {n_issues:,}. Open the <strong>Fixes</strong> sheet for the action list."
        f"</td></tr></table>"
    )


def _summary_card(value_html: str, label: str, sub: str, accent: str) -> str:
    font = f"font-family:{_FONT};"
    return (
        f'<td width="33%" valign="top" style="padding:0 6px;">'
        f'<table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e5e7eb;">'
        f'<tr><td height="4" style="background:{accent};font-size:0;line-height:0;">&nbsp;</td></tr>'
        f'<tr><td style="{font}padding:14px 16px 4px;font-size:26px;font-weight:700;color:{_INK};">'
        f"{value_html}</td></tr>"
        f'<tr><td style="{font}padding:0 16px 14px;font-size:11px;font-weight:600;color:#6b7280;'
        f'text-transform:uppercase;letter-spacing:.06em;">{escape(label)}'
        f'<div style="{font}font-size:12px;font-weight:400;color:#6b7280;text-transform:none;'
        f'letter-spacing:0;padding-top:2px;">{escape(sub)}</div></td></tr>'
        f"</table></td>"
    )


def _summary_cards(findings: dict[str, Any], block_title: str) -> str:
    """Three boxes: Total Sales · Policies with issues · Biggest issue (10/22 design)."""
    scanned = int(findings.get("scanned") or 0)
    n_issues = len(findings.get("problem_rows") or [])
    issues_pct = round(100.0 * n_issues / scanned) if scanned else 0
    stats = findings.get("team_stats") or {}
    teams = [t for t in stats if int((stats.get(t) or {}).get("sales") or 0) > 0]
    failures = [c for c in TEAM_TABLE_COLUMNS if c[1] != "product_correct"]

    def total(key: str) -> int:
        return sum(int((stats.get(t) or {}).get(key) or 0) for t in teams)

    big_header, big_key, big_group = max(failures, key=lambda c: total(c[1]))
    big_n = total(big_key)
    big_pct = round(100.0 * big_n / scanned) if scanned else 0
    big_accent = TEAM_GROUP_COLORS[big_group][0] if big_group in TEAM_GROUP_COLORS else _NAVY
    day = block_title.replace(" Analysis", "")
    cards = _summary_card(f"{scanned:,}", "Total sales", f"{day} sales day", _NAVY)
    cards += _summary_card(
        f'{n_issues:,} <span style="font-size:15px;font-weight:600;color:#6b7280;">({issues_pct}%)</span>',
        "Policies with issues",
        "Need at least one fix",
        "#b91c1c",
    )
    if big_n:
        cards += _summary_card(f"{big_n:,}", "Biggest issue", f"{big_header} · {big_pct}% of sales", big_accent)
    else:
        cards += _summary_card("0", "Biggest issue", "No checklist failures", _NAVY)
    return (
        f'<table width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 24px;">'
        f'<tr><td style="padding:0 0 0 0;"><table width="100%" cellpadding="0" cellspacing="0" '
        f'><tr>{cards}</tr></table></td></tr></table>'
    )


def build_html_checklist_classic(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    week: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    sent = when.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
    full = full_findings or run_findings
    n_issues = len(full.get("problem_rows") or [])
    section = (
        lambda title: (
            f'<div style="font-size:13px;font-weight:700;color:{_NAVY};'
            f'margin:0 0 8px;">{escape(title)}</div>'
        )
    )
    block_title = summary_title or _run_summary_title(when)
    block_subtitle = summary_subtitle or _run_summary_subtitle(when, full)
    subtitle = (
        f'<div style="font-size:11px;color:#4b5563;margin:-4px 0 10px;">'
        f'{escape(block_subtitle)}</div>'
    )
    _ = week
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style>body,table,td,div,p,span{{font-family:{_FONT};}}</style></head>
<body style="margin:0;padding:24px;font-family:{_FONT};background:#e5e1d4;">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:980px;margin:0 auto;background:#fff;border-radius:10px;border:1px solid #9ca3af;overflow:hidden;">
<tr><td style="background:{_NAVY};padding:22px 28px 20px;">
  <div style="font-size:11px;font-weight:700;color:#9fb3c8;letter-spacing:.12em;">{escape(EMAIL_REPORT_TITLE)}</div>
  <div style="font-size:26px;font-weight:700;color:#ffffff;padding-top:6px;">{escape(block_title)}</div>
  <div style="font-size:13px;color:#c9d6e3;padding-top:4px;">{escape(block_subtitle)} &nbsp;·&nbsp; Sent {escape(sent)}</div>
</td></tr>
<tr><td style="padding:24px 28px 28px;">
  {_summary_cards(full, block_title)}
  {_checklist_failure_snapshot_panel(full)}
  {section("TEAMS — checklist failures")}
  {_team_matrix_checklist(full)}
  <table width="100%" cellpadding="0" cellspacing="0" style="margin:22px 0 0;"><tr>
  <td style="background:#f3f5f8;border-left:4px solid {_NAVY};padding:14px 18px;font-size:14px;color:{_INK};">
  <strong>{n_issues:,} policies need fixes.</strong> Open the <strong>Fixes</strong> sheet in the attached
  workbook — each row lists what failed and what to correct.</td></tr></table>
</td></tr></table></body></html>"""


def build_html_checklist_pro(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    week: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    stamp = when.strftime("%A, %B %d, %Y · %I:%M %p").replace(" 0", " ")
    full = full_findings or run_findings
    n_issues = len(full.get("problem_rows") or [])
    block_title = summary_title or _run_summary_title(when)
    block_subtitle = summary_subtitle or _run_summary_subtitle(when, full)
    _ = week
    body = (
        f'<table width="100%" cellpadding="0" cellspacing="0">'
        f'<tr><td style="padding:20px 24px 24px;">'
        f'<table width="100%" cellpadding="0" cellspacing="0">'
        f'<tr><td style="padding:0 0 16px;">{_checklist_kpi_strip(full)}</td></tr>'
        f'<tr><td style="padding:0 0 16px;">{_checklist_top_finding_callout(full)}</td></tr>'
        f'<tr><td style="padding:0 0 16px;">{_checklist_failure_snapshot_panel_pro(full)}</td></tr>'
        f'<tr><td style="padding:0 0 16px;">{_team_matrix_checklist_agents(full)}</td></tr>'
        f"<tr><td>{_checklist_pro_footer(n_issues)}</td></tr>"
        f"</table>"
        f"</td></tr>"
        f"</table>"
    )
    return (
        f'<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
        f'<body style="margin:0;padding:24px 0;font-family:{_FONT};background:#e5e1d4;">'
        f'<table width="100%" cellpadding="0" cellspacing="0"><tr><td align="center">'
        f'<table width="{_EMAIL_WIDTH_PRO}" cellpadding="0" cellspacing="0" '
        f'style="width:{_EMAIL_WIDTH_PRO}px;background:#ffffff;border:{_BORDER};">'
        f"<tr><td>{_checklist_pro_header(when, block_title, block_subtitle, stamp)}</td></tr>"
        f"<tr><td>{body}</td></tr>"
        f"</table>"
        f"</td></tr></table>"
        f"</body></html>"
    )


def build_html_checklist(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    week: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
    pro_layout: bool | None = None,
) -> str:
    use_pro = USE_CHECKLIST_EMAIL_PRO_LAYOUT if pro_layout is None else pro_layout
    fn = build_html_checklist_pro if use_pro else build_html_checklist_classic
    return fn(
        run_findings,
        cumulative_findings,
        when,
        full_findings=full_findings,
        week=week,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )


def build_plain_checklist_classic(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    full = full_findings or run_findings
    scanned = int(full.get("scanned") or 0)
    n_issues = len(full.get("problem_rows") or [])
    issues_pct = round(100.0 * n_issues / scanned) if scanned else 0
    lines = [
        *_email_plain_head(),
        "9-item Before-Sales Clean Deal Checklist",
        when.strftime("%A, %B %d, %Y · %I:%M %p").replace(" 0", " "),
        "",
        summary_title or _run_summary_title(when),
        summary_subtitle or _run_summary_subtitle(when, full),
        "",
        f"Total Sales {scanned:,}",
        f"Policies w/ issues {n_issues:,} ({issues_pct}%)",
        "",
    ]
    snapshot_rows = _checklist_failure_snapshot_rows(full)
    if snapshot_rows:
        lines.append("Checklist failures by type")
        for _n, label, count, is_placeholder in snapshot_rows:
            desc = _checklist_email_description(label)
            if is_placeholder:
                lines.append(f"  {label} | {desc} | {PRICING_PLACEHOLDER_TAG} | —")
            else:
                pct = round(100.0 * (count or 0) / scanned) if scanned else 0
                lines.append(f"  {label} | {desc} | {count:,} | {pct}%")
        lines.append("")
    lines.extend(
        [
        "Team checklist failures",
        " | ".join(CHECKLIST_TABLE_HEADERS),
        ]
    )
    stats = full.get("team_stats") or {}
    for team in _team_display_order(stats):
        s = stats.get(team) or {}
        tally = _checklist_tally_dict(s)
        tally["Team"] = team
        lines.append(" | ".join(str(tally.get(h, "")) for h in CHECKLIST_TABLE_HEADERS))
    lines.append("")
    lines.append(f"Problem policies: {n_issues:,}. Open Fixes sheet for the action list.")
    return "\n".join(lines)


def build_plain_checklist_pro(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    full = full_findings or run_findings
    scanned = int(full.get("scanned") or 0)
    n_issues = len(full.get("problem_rows") or [])
    issues_pct = round(100.0 * n_issues / scanned) if scanned else 0
    block_title = summary_title or _run_summary_title(when)
    block_subtitle = summary_subtitle or _run_summary_subtitle(when, full)
    lines = [
        *_email_plain_head(),
        f"{block_title} · {block_subtitle} · 9-item checklist",
        when.strftime("%A, %B %d, %Y · %I:%M %p").replace(" 0", " "),
        "",
        f"Total Sales: {scanned:,}  |  Policies w/ issues: {n_issues:,} ({issues_pct}%)",
        "",
    ]
    status_counts = full.get("contract_status_counts") or {}
    if status_counts:
        status_line = " · ".join(
            f"{status} {n:,}"
            for status, n in sorted(status_counts.items(), key=lambda item: (-item[1], item[0]))
        )
        lines.append(f"Contract status: {status_line}")
        lines.append("")
    failure_items = _checklist_failure_items(full)
    snapshot_rows = _checklist_failure_snapshot_rows(full)
    if failure_items:
        _n, top_label, top_count = failure_items[0]
        top_pct = round(100.0 * top_count / scanned) if scanned else 0
        lines.append(
            f"Top finding: {top_label} affects {top_count:,} policies ({top_pct}% of sales)."
        )
        lines.append("")
    if snapshot_rows:
        lines.append("Checklist failures by type")
        for _num, label, count, is_placeholder in snapshot_rows:
            desc = _checklist_email_description(label)
            if is_placeholder:
                lines.append(f"  {label} | {desc} | {PRICING_PLACEHOLDER_TAG} | —")
            else:
                pct = round(100.0 * (count or 0) / scanned) if scanned else 0
                lines.append(f"  {label} | {desc} | {count:,} | {pct}%")
        lines.append("")
    lines.append("TEAMS + AGENTS")
    lines.append(" | ".join(CHECKLIST_AGENT_TALLY_HEADERS))
    for row in checklist_agent_tally_rows(full):
        lines.append(" | ".join(str(row.get(h, "")) for h in CHECKLIST_AGENT_TALLY_HEADERS))
    lines.append("")
    lines.append(f"Problem policies: {n_issues:,}. Open Fixes sheet for the action list.")
    return "\n".join(lines)


def build_plain_checklist(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
    pro_layout: bool | None = None,
) -> str:
    use_pro = USE_CHECKLIST_EMAIL_PRO_LAYOUT if pro_layout is None else pro_layout
    fn = build_plain_checklist_pro if use_pro else build_plain_checklist_classic
    return fn(
        run_findings,
        cumulative_findings,
        when,
        full_findings=full_findings,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )


def build_html_v2(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    week: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    stamp = when.strftime("%A, %B %d, %Y · %I:%M %p").replace(" 0", " ")
    full = full_findings or run_findings
    n_issues = len(full.get("problem_rows") or [])
    section = (
        lambda title: (
            f'<div style="font-size:13px;font-weight:700;color:{_NAVY};'
            f'margin:0 0 8px;">{escape(title)}</div>'
        )
    )
    block_title = summary_title or _run_summary_title(when)
    block_subtitle = summary_subtitle or _run_summary_subtitle(when, full)
    subtitle = (
        f'<div style="font-size:11px;color:#4b5563;margin:-4px 0 10px;">'
        f'{escape(block_subtitle)}</div>'
    )
    _ = week
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;font-family:{_FONT};background:#e5e1d4;">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:980px;margin:0 auto;background:#fff;border-radius:10px;border:1px solid #9ca3af;overflow:hidden;">
<tr><td style="background:{_NAVY};padding:20px 24px;">
  {_email_header_html(on_navy=True)}
  <div style="font-size:0.78rem;color:{_LABEL};margin-top:6px;">{escape(stamp)}</div>
</td></tr>
<tr><td style="padding:20px 24px 24px;">
  {section(block_title)}
  {subtitle}
  {_summary_row_v2(full)}
  {section("TEAMS + AGENTS")}
  {_team_matrix_v2(full)}
  <p style="margin:16px 0 0;font-size:12px;color:#4b5563;">
    Problem policies (this run CSV): {n_issues:,}. Fixes + Detail + Agent Tally sheets attached.
  </p>
</td></tr></table></body></html>"""


def build_plain_v2(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    # Plain-text alternative carries no visual styling either way — reuse the
    # legacy body rather than duplicate it.
    return build_plain_legacy(
        run_findings,
        cumulative_findings,
        when,
        full_findings=full_findings,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )


def build_html(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    week: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    if USE_CHECKLIST_EMAIL:
        fn = build_html_checklist
    elif USE_REDESIGNED_EMAIL:
        fn = build_html_v2
    else:
        fn = build_html_legacy
    return fn(
        run_findings,
        cumulative_findings,
        when,
        full_findings=full_findings,
        week=week,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )


def build_plain(
    run_findings: dict[str, Any],
    cumulative_findings: dict[str, Any],
    when: datetime,
    *,
    full_findings: dict[str, Any] | None = None,
    summary_title: str | None = None,
    summary_subtitle: str | None = None,
) -> str:
    if USE_CHECKLIST_EMAIL:
        fn = build_plain_checklist
    elif USE_REDESIGNED_EMAIL:
        fn = build_plain_v2
    else:
        fn = build_plain_legacy
    return fn(
        run_findings,
        cumulative_findings,
        when,
        full_findings=full_findings,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )


def _merge_recipients(
    settings: dict[str, Any], extra: str | list[str] | None
) -> tuple[list[str], int, list[str]]:
    try:
        from command_center.email_report import merge_recipients

        return merge_recipients(list(settings.get("to_emails") or []), extra)
    except Exception:
        merged = list(settings.get("to_emails") or [])
        return merged, 0, []


def _analysis_recipients(
    settings: dict[str, Any], extra: str | list[str] | None
) -> tuple[list[str], int, list[str]]:
    """Analysis finish email: analysis_to_emails when set; else config + extras."""
    dedicated = list(settings.get("analysis_to_emails") or [])
    if dedicated:
        return dedicated, 0, []
    return _merge_recipients(settings, extra)


def _analysis_cc_recipients(settings: dict[str, Any], to_list: list[str]) -> list[str]:
    """Analysis finish email CC: analysis_cc_emails (deduped, never repeats a To address)."""
    raw = settings.get("analysis_cc_emails") or []
    if isinstance(raw, str):
        raw = [p.strip() for p in raw.replace("\n", ",").split(",")]
    to_lower = {str(a).strip().lower() for a in to_list}
    cc: list[str] = []
    for addr in raw:
        addr = str(addr or "").strip()
        if addr and addr.lower() not in to_lower and addr.lower() not in {c.lower() for c in cc}:
            cc.append(addr)
    return cc


def _xlsx_styles():
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    fill = PatternFill("solid", fgColor="1F4E78")
    font = Font(color="FFFFFF", bold=True, size=11)
    body_font = Font(size=11)
    thin = Border(
        left=Side(style="thin", color="D0D5DD"),
        right=Side(style="thin", color="D0D5DD"),
        top=Side(style="thin", color="D0D5DD"),
        bottom=Side(style="thin", color="D0D5DD"),
    )
    alt = PatternFill("solid", fgColor="F8FAFC")
    return fill, font, body_font, thin, alt


def _estimate_wrapped_lines(text: str, col_width_chars: int) -> int:
    """Rough wrapped line count for openpyxl column width (character units)."""
    if not str(text or "").strip():
        return 1
    width = max(8, int(col_width_chars))
    total = 0
    for raw_line in str(text).splitlines():
        line = raw_line.strip()
        if not line:
            total += 1
            continue
        total += max(1, (len(line) + width - 1) // width)
    return max(1, total)


def _fixes_row_line_count(detail_col: str, fix_col: str) -> int:
    """Row height for Fixes sheet — account for multi-line Fix Needed cells."""
    detail = str(detail_col or "").strip()
    fix = str(fix_col or "").strip()
    detail_lines = _estimate_wrapped_lines(detail.replace(", ", "\n"), 44)
    fix_lines = _estimate_wrapped_lines(fix, 76)
    return max(detail_lines, fix_lines, 1)


def _write_sheet_header(ws, headers, fill, font, thin) -> None:
    from openpyxl.styles import Alignment

    ws.append(headers)
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        cell.border = thin
    ws.row_dimensions[1].height = 28


def _append_tally_sheet(wb, title: str, headers: list[str], rows: list[dict[str, Any]]) -> None:
    fill, font, body_font, thin, alt = _xlsx_styles()
    ws = wb.create_sheet(title)
    _write_sheet_header(ws, headers, fill, font, thin)
    for i, row in enumerate(rows):
        ws.append([row.get(h, "") for h in headers])
        for cell in ws[ws.max_row]:
            cell.border = thin
            cell.font = body_font
            if i % 2 == 1:
                cell.fill = alt
    ws.auto_filter.ref = ws.dimensions
    ws.freeze_panes = "A2"


DETAIL_DROP_COLUMNS = frozenset({"Down Payment", "Down Pmt Amount"})
DETAIL_RENAME = {"Monthly Cost": "Monthly Price"}


def _detail_sheet_headers(headers: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for header in headers:
        if header in DETAIL_DROP_COLUMNS:
            continue
        name = DETAIL_RENAME.get(header, header)
        if name in seen:
            continue
        out.append(name)
        seen.add(name)
    return out


def _detail_sheet_rows(
    rows: list[dict[str, str]],
    headers: list[str],
) -> list[dict[str, str]]:
    mapped: list[dict[str, str]] = []
    for row in rows:
        rec: dict[str, str] = {}
        for header in headers:
            if header in DETAIL_DROP_COLUMNS:
                continue
            name = DETAIL_RENAME.get(header, header)
            value = str(row.get(header) or "")
            if name not in rec or not rec[name]:
                rec[name] = value
        mapped.append(rec)
    return mapped


_MILEAGE_READING_RE = re.compile(r"zeroes:\s*([^—]+)")


def _with_mileage_reading(failed: str, row: dict[str, Any]) -> str:
    """'Mileage Ends in 000' -> 'Mileage Ends in 000 (84,000)' using the odometer read at scrape time."""
    header = CHECKLIST_BY_KEY["mileage"]["email_header"]
    if header not in failed:
        return failed
    match = _MILEAGE_READING_RE.search(str(row.get("mileage_check") or ""))
    reading = match.group(1).strip() if match else str(row.get("odometer") or "").strip()
    if not reading:
        return failed
    return failed.replace(header, f"{header} ({reading})", 1)


def new_updates_attachment(
    report: Path | None = None,
    *,
    findings: dict[str, Any] | None = None,
    tally_findings: dict[str, Any] | None = None,
    detail_rows: list[dict[str, str]] | None = None,
    detail_headers: list[str] | None = None,
) -> Path | None:
    """Build the Results workbook: Fixes sheet only. (Detail + Agent Tally removed 10/22.)"""
    if not findings or not int(findings.get("scanned") or 0):
        return None
    tally = tally_findings or findings
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment
    except ImportError:
        return None

    fill, font, body_font, thin, alt = _xlsx_styles()
    out = Workbook()
    out.remove(out.active)

    # Sheet 1 — Fixes (problem rows only)
    if USE_CHECKLIST_EMAIL:
        fixes_headers = [
            "Quote ID",
            "Agent Code",
            "Team",
            "Failed Components",
            "Fix Needed",
        ]
    else:
        fixes_headers = [
            "Quote ID",
            "Agent",
            "Team",
            "Issues",
            "Fix Needed",
        ]
    # 10/22: Odometer / Vehicle Odometer / Mileage Match columns removed; the flagged reading
    # now sits in Failed Components, e.g. "Mileage Ends in 000 (84,000)".
    fixes_headers = fixes_headers + ["Mileage Check"]
    ws_fixes = out.create_sheet("Fixes", 0)
    _write_sheet_header(ws_fixes, fixes_headers, fill, font, thin)
    for i, row in enumerate(findings.get("problem_rows") or []):
        if USE_CHECKLIST_EMAIL:
            detail_col = row.get("failed_components") or failed_component_titles(
                failed_component_keys(row.get("labels") or [])
            )
            fix_col = row.get("fix_needed") or fix_needed_for_checklist(
                row, row.get("labels") or []
            )
        else:
            detail_col = "\n".join(row.get("issues") or [])
            fix_col = row.get("fix_needed") or fix_needed_for_labels(row.get("labels") or [])
        if USE_CHECKLIST_EMAIL:
            detail_col = _with_mileage_reading(str(detail_col), row)
        values = [
            row.get("quote") or "",
            (row.get("agent_code") or "") if USE_CHECKLIST_EMAIL else (row.get("agent") or ""),
            row.get("team") or "",
            detail_col,
            fix_col,
            row.get("mileage_check") or "",
        ]
        ws_fixes.append(values)
        line_count = _fixes_row_line_count(str(detail_col), str(fix_col))
        for col_idx, cell in enumerate(ws_fixes[ws_fixes.max_row], start=1):
            cell.border = thin
            cell.font = body_font
            wrap = col_idx in (4, 5)
            cell.alignment = Alignment(
                wrap_text=wrap,
                vertical="top" if wrap else "center",
            )
            if i % 2 == 1:
                cell.fill = alt
        ws_fixes.row_dimensions[ws_fixes.max_row].height = max(28, 15 * line_count + 10)
    col_widths = {"A": 16, "B": 22, "C": 12, "D": 48, "E": 80}
    for letter, width in col_widths.items():
        ws_fixes.column_dimensions[letter].width = width
    if ws_fixes.max_row > 1:
        ws_fixes.auto_filter.ref = ws_fixes.dimensions
    ws_fixes.freeze_panes = "A2"

    # Agent Tally sheet removed from the attachment 10/22 (Fixes only).

    dest_dir = (Path(report).parent if report else REPORT_XLSX.parent)
    dest = dest_dir / "Sales Analysis - Findings.xlsx"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        out.save(dest)
    except Exception:
        dest = Path("/workspace") / "Sales Analysis - Findings.xlsx"
        out.save(dest)
    return dest



# ---------------------------------------------------------------------------
# Findings email delivery hardening (2026-10-22, receipts for S.D.I.R).
# S.D.I.R (Desktop\S.D.I.R\sdir.py _findings_receipt) reads the receipts written here:
#   <this bot folder>\sdir_email_receipts\YYYY-MM-DD.json  = JSON list of send records.
# ---------------------------------------------------------------------------
XLSX_MIME = ("application", "vnd.openxmlformats-officedocument.spreadsheetml.sheet")
RECEIPTS_DIR = Path(__file__).resolve().parent / "sdir_email_receipts"
SEND_RETRY_DELAY_S = 30
FORCE_RESEND_ENV = "CK_FINDINGS_FORCE_RESEND"
_sleep = time.sleep  # patched in tests
_ADDR_RE = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+$")


class DuplicateFindingsEmail(RuntimeError):
    """The same Findings email was already sent today; not sent again."""


def _clean_addresses(raw: Any, skip: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Return (valid deduped addresses, invalid tokens). Accepts str / list, ',' ';' or newline separated,
    'Name <a@b>' forms, stray quotes/brackets/whitespace. `skip` = lowercase addresses already used."""
    if not raw:
        return [], []
    parts = [raw] if isinstance(raw, str) else [str(p) for p in raw if p is not None]
    tokens: list[str] = []
    for part in parts:
        tokens.extend(t for t in re.split(r"[,;\n\r]+", part) if t.strip())
    seen = set(skip or set())
    valid: list[str] = []
    invalid: list[str] = []
    for tok in tokens:
        tok = tok.strip().strip("'\"").strip()
        if not tok:
            continue
        addr = (getaddresses([tok]) or [("", "")])[0][1].strip().strip("<>").strip()
        if not addr or not _ADDR_RE.match(addr):
            invalid.append(tok)
            continue
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        valid.append(addr)
    return valid, invalid


def _msgid_domain(from_email: str) -> str:
    dom = str(from_email or "").rpartition("@")[2].strip().strip(">").lower()
    return dom if dom and "." in dom else "example.com"


def _xlsx_attachment(path: Path, name: str) -> MIMEBase:
    """xlsx part: real xlsx MIME type, base64 body, RFC 2231 filename*=utf-8''... always; the plain quoted
    filename is added only when the name is pure ASCII (same value, so no client can pick a different one)."""
    from urllib.parse import quote

    is_ascii = name.isascii()
    part = MIMEBase(*XLSX_MIME)
    del part["Content-Type"]
    ct_name = name if is_ascii else Header(name, "utf-8").encode()
    part["Content-Type"] = f'{XLSX_MIME[0]}/{XLSX_MIME[1]}; name="{ct_name}"'
    part.set_payload(path.read_bytes())
    encoders.encode_base64(part)
    ext = f"filename*=utf-8''{quote(name, safe='')}"
    value = f'attachment; filename="{name}";\n {ext}' if is_ascii else f"attachment;\n {ext}"
    part["Content-Disposition"] = Header(value, "us-ascii").encode(splitchars=";", maxlinelen=998)
    return part


def _receipt_file(when: datetime) -> Path:
    return RECEIPTS_DIR / f"{when:%Y-%m-%d}.json"


def _read_receipts(when: datetime) -> list[dict[str, Any]]:
    try:
        data = json.loads(_receipt_file(when).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _write_receipt(entry: dict[str, Any]) -> str:
    """Append one record to today's receipts file (atomic replace). Never raises; returns path or ''."""
    try:
        now = datetime.now()
        RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
        items = _read_receipts(now)
        items.append(entry)
        target = _receipt_file(now)
        tmp = target.with_suffix(f".json.tmp{os.getpid()}")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
        return str(target)
    except Exception:  # noqa: BLE001 - a receipt problem must never block or fail the email
        return ""


def _smtp_patched_for_trial() -> bool:
    """sdir_ck_launch --email-to (TRIAL) swaps smtplib.SMTP.sendmail for a redirect."""
    fn = getattr(smtplib.SMTP, "sendmail", None)
    return "<locals>" in str(getattr(fn, "__qualname__", ""))


def _prior_send(source_name: str, envelope: list[str], *, team: str = "") -> dict[str, Any] | None:
    """Today's earlier real (non-trial) send of this same results file to this same envelope
    (and the same team: "" = the main email, so a team copy never blocks the main one or another team)."""
    env_key = sorted(a.lower() for a in envelope)
    for it in reversed(_read_receipts(datetime.now())):
        if (
            it.get("state") == "sent"
            and not it.get("trial")
            and it.get("source_csv") == source_name
            and str(it.get("team") or "") == team
            and sorted(str(a).lower() for a in (it.get("envelope") or [])) == env_key
            and int(it.get("accepted_count") or 0) > 0
        ):
            return it
    return None


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [c for c, _m in (exc.recipients or {}).values()]
        return bool(codes) and all(400 <= int(c) < 500 for c in codes)
    if isinstance(exc, smtplib.SMTPResponseException):
        return 400 <= int(exc.smtp_code) < 500
    if isinstance(exc, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, socket.timeout,
                        TimeoutError, ConnectionError, socket.gaierror)):
        return True
    return isinstance(exc, OSError) and not isinstance(exc, smtplib.SMTPException)


def _smtp_send_once(settings: dict[str, Any], envelope: list[str], payload: str) -> tuple[dict, bool]:
    """One SMTP session. Returns (refused dict, reached_data). Raises on failure; the exception carries
    `.reached_data` so the caller never retries once the message body may have been handed over."""
    reached = False
    try:
        with smtplib.SMTP(settings["smtp_host"], int(settings["smtp_port"]), timeout=180) as smtp:
            if settings.get("use_tls"):
                smtp.starttls()
            smtp.login(settings["smtp_user"], settings["smtp_password"])
            reached = True
            refused = smtp.sendmail(settings["from_email"], envelope, payload) or {}
        return dict(refused), reached
    except BaseException as exc:  # noqa: BLE001
        try:
            exc.reached_data = reached  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        raise


def _send_with_retry(settings: dict[str, Any], envelope: list[str], payload: str) -> tuple[dict, int]:
    """Send; retry ONCE after SEND_RETRY_DELAY_S on a transient error (network / SMTP 4xx).
    Never retries 5xx / auth errors, and never retries a network drop after the SMTP transaction
    started unless the server explicitly answered 4xx (so no double delivery)."""
    attempt = 1
    while True:
        try:
            refused, _ = _smtp_send_once(settings, envelope, payload)
            return refused, attempt
        except Exception as exc:  # noqa: BLE001
            explicit_4xx = isinstance(exc, (smtplib.SMTPResponseException, smtplib.SMTPRecipientsRefused))
            safe = (not getattr(exc, "reached_data", False)) or explicit_4xx
            if attempt >= 2 or not _is_transient(exc) or not safe:
                exc.attempts = attempt  # type: ignore[attr-defined]
                raise
            attempt += 1
            _sleep(SEND_RETRY_DELAY_S)


def deliver_analysis_findings_email(
    settings: dict[str, Any],
    csv_path: Path,
    *,
    extra_recipients: str | list[str] | None = None,
    finished_at: datetime | None = None,
    subject_prefix: str = "",
) -> dict[str, Any]:
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Results CSV not found: {path}")

    rows, headers = read_rows(path)
    when = finished_at or datetime.now()
    raw_to, extra_count, invalid = _analysis_recipients(settings, extra_recipients)
    return _send_findings(
        settings,
        path,
        rows,
        headers,
        when,
        raw_to,
        lambda merged: _analysis_cc_recipients(settings, merged),
        invalid=invalid,
        extra_count=extra_count,
        subject_prefix=subject_prefix,
    )


def _send_findings(
    settings: dict[str, Any],
    path: Path,
    rows: list[dict[str, str]],
    headers: list[str],
    when: datetime,
    raw_to: list[str],
    cc_for: Any,
    *,
    invalid: list[str] | None = None,
    extra_count: int = 0,
    subject_prefix: str = "",
    team: str = "",
) -> dict[str, Any]:
    """Build + send one Findings email from `rows`. team="" is the main S.D.I.R email (tally store,
    Desktop xlsx, untagged receipt); a team code is an affiliate copy (no tally, team-named xlsx,
    receipt kind=affiliate + team, duplicate guard per team)."""
    run_findings, summary_title, summary_subtitle = resolve_run_summary(rows, when)
    full_findings = run_findings
    if team:
        summary_title = f"{team} · {summary_title}"
    else:
        upsert_tally_store(rows, when)
    html = build_html(
        full_findings,
        full_findings,
        when,
        full_findings=full_findings,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )
    plain = build_plain(
        full_findings,
        full_findings,
        when,
        full_findings=full_findings,
        summary_title=summary_title,
        summary_subtitle=summary_subtitle,
    )
    expected_xlsx = "Sales Analysis - Findings.xlsx"
    if team:
        expected_xlsx = f"Sales Analysis - Findings - {team}.xlsx"
        report_seed = AFFILIATE_XLSX_DIR / team / expected_xlsx
    else:
        report_seed = REPORT_XLSX
    attach_path = new_updates_attachment(
        report_seed,
        findings=full_findings,
        tally_findings=full_findings,
        detail_rows=rows,
        detail_headers=headers,
    )
    attach_name = attach_path.name if attach_path else ""
    run_folder_xlsx: Path | None = None
    if attach_path and attach_path.is_file():
        run_folder_xlsx = path.parent / f"{path.stem}_{expected_xlsx}"
        try:
            shutil.copy2(attach_path, run_folder_xlsx)
        except OSError:
            run_folder_xlsx = None

    merged, bad_to = _clean_addresses(raw_to)
    cc_list, bad_cc = _clean_addresses(cc_for(merged), skip={a.lower() for a in merged})
    invalid = list(invalid or []) + bad_to + bad_cc
    if not merged:
        raise ValueError("No email recipients after merging config and per-run extras.")
    all_recipients = list(merged) + cc_list
    tag = {"kind": "affiliate", "team": team} if team else {}

    trial = _smtp_patched_for_trial()
    prior = (
        None if (trial or os.environ.get(FORCE_RESEND_ENV) == "1")
        else _prior_send(path.name, all_recipients, team=team)
    )
    if prior:
        _write_receipt({
            "at": datetime.now().isoformat(timespec="seconds"), "state": "skipped_duplicate",
            "source_csv": path.name, **tag, "to": merged, "cc": cc_list, "envelope": all_recipients,
            "prior_at": prior.get("at"), "prior_message_id": prior.get("message_id"),
        })
        raise DuplicateFindingsEmail(
            f"duplicate blocked - {path.name}{f' ({team})' if team else ''} already sent today at "
            f"{prior.get('at')} (accepted {prior.get('accepted_count')}/{prior.get('envelope_count')}, "
            f"Message-ID {prior.get('message_id')}); set {FORCE_RESEND_ENV}=1 to send again"
        )

    scanned = int(run_findings.get("scanned") or len(rows))
    subject = _email_subject(when, subject_prefix, policy_count=scanned)
    message_id = make_msgid(domain=_msgid_domain(settings["from_email"]))

    message = MIMEMultipart("mixed")
    message["Subject"] = Header(subject, "utf-8")  # RFC 2047 encoded-word (em dash safe)
    message["From"] = settings["from_email"]
    message["To"] = ", ".join(merged)
    if cc_list:
        message["Cc"] = ", ".join(cc_list)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = message_id
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(plain, "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    message.attach(alt)
    attached = False
    if attach_path and attach_path.is_file():
        message.attach(_xlsx_attachment(attach_path, expected_xlsx if team else attach_path.name))
        attached = True

    if attached and attach_name != expected_xlsx:
        attach_name = expected_xlsx
    base_receipt = {
        "source_csv": path.name, **tag, "subject": subject, "message_id": message_id,
        "to": merged, "cc": cc_list, "envelope": all_recipients, "envelope_count": len(all_recipients),
        "attachment": attach_name if attached else "", "trial": trial,
    }
    try:
        refused_raw, attempts = _send_with_retry(settings, all_recipients, message.as_string())
    except Exception as exc:  # noqa: BLE001
        refused_info = {}
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            refused_info = {k: [int(v[0]), str(v[1])] for k, v in (exc.recipients or {}).items()}
        _write_receipt({
            "at": datetime.now().isoformat(timespec="seconds"), "state": "failed", **base_receipt,
            "accepted": [], "accepted_count": 0, "refused": refused_info,
            "attempts": int(getattr(exc, "attempts", 1) or 1),
            "error": f"{type(exc).__name__}: {exc}"[:400],
        })
        raise
    refused = {
        str(k): [int(v[0]), v[1].decode("utf-8", "replace") if isinstance(v[1], bytes) else str(v[1])]
        for k, v in refused_raw.items()
    }
    refused_lower = {k.lower() for k in refused}
    accepted = [a for a in all_recipients if a.lower() not in refused_lower]
    receipt_path = _write_receipt({
        "at": datetime.now().isoformat(timespec="seconds"), "state": "sent", **base_receipt,
        "accepted": accepted, "accepted_count": len(accepted), "refused": refused, "attempts": attempts,
    })

    return {
        "primary": merged[0],
        "recipient_count": len(merged),
        "cc": ", ".join(cc_list),
        "cc_count": len(cc_list),
        "envelope_count": len(all_recipients),
        "extra_count": extra_count,
        "invalid": invalid,
        "attached": attached,
        "csv_name": attach_name or expected_xlsx,
        "attachment_name": attach_name or expected_xlsx,
        "kind": "affiliate_findings" if team else "analysis_findings",
        **({"team": team} if team else {}),
        "scanned": run_findings["scanned"],
        "scanned_full": full_findings["scanned"],
        "problem_rows": len(full_findings["problem_rows"]),
        "source_complete_csv": path.name,
        "run_folder_xlsx": run_folder_xlsx.name if run_folder_xlsx else "",
        "sms_footer": "Analysis findings email sent",
        "to_list": merged,
        "cc_list": cc_list,
        "accepted": accepted,
        "accepted_count": len(accepted),
        "refused": refused,
        "attempts": attempts,
        "message_id": message_id,
        "receipt_path": receipt_path,
        "trial": trial,
    }


# ---------------------------------------------------------------------------
# Affiliate (team) copies (2026-11-23, Owner): after the main Findings email, each team in
# config.ini [sdir_affiliates] gets its own email built from only its rows. The main email is unchanged.
# ---------------------------------------------------------------------------
AFFILIATE_XLSX_DIR = _BOT_ROOT / "sdir_affiliate_xlsx"
# Config spellings -> roster code (roster uses letter O in VO3 and V010 for "V10").
_AFFILIATE_TEAM_ALIASES = {"V03": "VO3", "V10": "V010", "VO10": "V010"}


def affiliate_team_code(raw: str) -> str:
    text = str(raw or "").strip().upper()
    return canonical_team(_AFFILIATE_TEAM_ALIASES.get(text, text))


def rows_for_team(
    rows: list[dict[str, str]], team: str, lookup: dict[str, dict[str, str]] | None = None
) -> list[dict[str, str]]:
    """Only the rows whose team (same rule as the main email's TEAMS table) is `team`."""
    if lookup is None:
        lookup = load_manager_lookup()
    return [r for r in rows if team_for_row(r, lookup) == team]


def _send_team_no_sales(
    settings: dict[str, Any],
    path: Path,
    all_rows: list[dict[str, str]],
    when: datetime,
    team: str,
    raw_to: list[str],
    raw_cc: list[str],
    subject_prefix: str = "",
) -> dict[str, Any]:
    """Short plain-text notice: this team had no sales in the report."""
    merged, _bad_to = _clean_addresses(raw_to)
    cc_list, _bad_cc = _clean_addresses(raw_cc, skip={a.lower() for a in merged})
    if not merged:
        raise ValueError(f"No email recipients for team {team}.")
    all_recipients = list(merged) + cc_list
    tag = {"kind": "affiliate", "team": team}
    trial = _smtp_patched_for_trial()
    prior = (
        None if (trial or os.environ.get(FORCE_RESEND_ENV) == "1")
        else _prior_send(path.name, all_recipients, team=team)
    )
    if prior:
        raise DuplicateFindingsEmail(
            f"duplicate blocked - {path.name} ({team}) no-sales notice already sent today at {prior.get('at')}"
        )
    dates = _effective_dates_from_rows(all_rows)
    if len(dates) > 1:
        day_text = f"Effective Dates {dates[0]:%m/%d/%Y} – {dates[-1]:%m/%d/%Y}"
    elif dates:
        day_text = f"Effective Date {dates[0]:%m/%d/%Y}"
    else:
        day_text = f"Effective Date {_run_day_ct(when):%m/%d/%Y}"
    subject = _email_subject(when, f"{subject_prefix}[{team}] ", policy_count=0)
    body = (
        f"{EMAIL_REPORT_TITLE}\n\n"
        f"No sales for team {team} in this report ({day_text}).\n"
        f"The full report covered {len(all_rows):,} policies; none were {team}.\n\n"
        f"- S.D.I.R\n"
    )
    message_id = make_msgid(domain=_msgid_domain(settings["from_email"]))
    message = MIMEText(body, "plain", "utf-8")
    message["Subject"] = Header(subject, "utf-8")
    message["From"] = settings["from_email"]
    message["To"] = ", ".join(merged)
    if cc_list:
        message["Cc"] = ", ".join(cc_list)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = message_id
    base_receipt = {
        "source_csv": path.name, **tag, "subject": subject, "message_id": message_id,
        "to": merged, "cc": cc_list, "envelope": all_recipients, "envelope_count": len(all_recipients),
        "attachment": "", "no_sales": True, "trial": trial,
    }
    try:
        refused_raw, attempts = _send_with_retry(settings, all_recipients, message.as_string())
    except Exception as exc:  # noqa: BLE001
        _write_receipt({
            "at": datetime.now().isoformat(timespec="seconds"), "state": "failed", **base_receipt,
            "accepted": [], "accepted_count": 0, "refused": {},
            "attempts": int(getattr(exc, "attempts", 1) or 1),
            "error": f"{type(exc).__name__}: {exc}"[:400],
        })
        raise
    refused_lower = {str(k).lower() for k in refused_raw}
    accepted = [a for a in all_recipients if a.lower() not in refused_lower]
    _write_receipt({
        "at": datetime.now().isoformat(timespec="seconds"), "state": "sent", **base_receipt,
        "accepted": accepted, "accepted_count": len(accepted),
        "refused": {str(k): str(v) for k, v in refused_raw.items()}, "attempts": attempts,
    })
    return {
        "kind": "affiliate_no_sales", "team": team, "scanned": 0, "to_list": merged, "cc_list": cc_list,
        "accepted_count": len(accepted), "message_id": message_id, "trial": trial,
    }


def deliver_affiliate_findings_emails(
    settings: dict[str, Any],
    csv_path: Path,
    *,
    finished_at: datetime | None = None,
    subject_prefix: str = "",
    only_to: str = "",
) -> list[dict[str, Any]]:
    """One email per team in settings["affiliates"] (from config.ini [sdir_affiliates]).
    Never raises: each team's result (or error) is one entry in the returned list, so a team
    failing never stops the other teams. `only_to` (trial) replaces every To/Cc with that address."""
    aff = settings.get("affiliates") or {}
    if not aff.get("enabled") or not aff.get("teams"):
        return []
    path = Path(csv_path)
    if not path.exists():
        return [{"team": "", "ok": False, "error": f"Results CSV not found: {path}"}]
    rows, headers = read_rows(path)
    when = finished_at or datetime.now()
    lookup = load_manager_lookup()
    results: list[dict[str, Any]] = []
    for raw_team, to in aff["teams"].items():
        team = affiliate_team_code(raw_team)
        raw_to = [only_to] if only_to else list(to or [])
        raw_cc = [] if only_to else list(aff.get("cc") or [])
        try:
            team_rows = rows_for_team(rows, team, lookup)
            if team_rows:
                out = _send_findings(
                    settings, path, team_rows, headers, when, raw_to, lambda _merged, cc=raw_cc: cc,
                    subject_prefix=f"{subject_prefix}[{team}] ", team=team,
                )
            else:
                out = _send_team_no_sales(settings, path, rows, when, team, raw_to, raw_cc, subject_prefix)
            results.append({
                "team": team, "ok": True, "rows": len(team_rows), "kind": out.get("kind"),
                "to": out.get("to_list"), "cc": out.get("cc_list"),
                "accepted_count": out.get("accepted_count"), "message_id": out.get("message_id"),
            })
        except Exception as exc:  # noqa: BLE001 - one team failing must not stop the rest
            results.append({"team": team, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
    return results


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/workspace/ck_analysis_report.xlsx")
    if src.suffix.lower() == ".csv":
        rows, _ = read_rows(src)
    else:
        raise SystemExit("pass a COMPLETE csv path")
    data = collect_findings(rows)
    print(
        f"scanned={data['scanned']} m2m={data['m2m']} issues={len(data['problem_rows'])} "
        f"counts={data['issue_counts']} waived={data['waived_count']} ${data['waived_total']}"
    )
