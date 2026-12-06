"""APPLIED 2026-10-16 in LOG_ONLY mode (see DEFAULT_MODE below). Originally a proposal.

Pure helpers (no selenium) for the PrivateCompany2 "Please Confirm / customer matches another
customer" popup (#modal-found-customer-email).

What the popup really shows (screenshot runs/20261009_113552/397035_duplicate_customer.png):
    "The customer's information matches another customer with an PrivateCompany2 loan.
     Please confirm the email address below belongs to this customer.
     If it is NOT the same customer, please Press No.
     <matched customer's email>              [Yes] [No]"
So the ONLY identity the popup exposes is the matched customer's EMAIL. The guard
therefore decides on that email, and (best effort) re-checks whatever PrivateCompany2 pre-fills
afterwards. Names / address / PrivateCompany2 customer id are not in the popup.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
FALLBACK_DOMAINS = ("example.net", "example.com")  # mirrors qol_helpers.cell_phone_fallback_emails
MODAL_TEXT_MARKERS = ("matches another customer", "please confirm")
NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}
EMPTY_TOKENS = {"", "nan", "none", "null", "0"}

ERROR_TYPE = "duplicate_customer_mismatch"

# Popup guard mode when env NCB_POPUP_GUARD is unset:
#   "log_only" = log what WOULD be blocked, still click Yes exactly as before (current rollout)
#   "enforce"  = fail the row as duplicate_customer_mismatch instead of clicking Yes
#   "off"      = guard disabled (old behaviour, no extra logging)
# To switch to enforce: change this ONE line to "enforce" (or set env NCB_POPUP_GUARD=enforce for a run).
DEFAULT_MODE = "log_only"


def only_digits(value: object) -> str:
    return re.sub(r"\D", "", str(value or ""))


def looks_like_found_customer_text(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in MODAL_TEXT_MARKERS)


def extract_matched_email(modal_text: str) -> str:
    """Matched customer's email as shown in the popup ('' if none readable)."""
    found = EMAIL_RE.findall(modal_text or "")
    return found[-1].strip().lower() if found else ""


def allowed_emails_for_row(row_email: object, cell: object) -> set[str]:
    """Emails that legitimately identify THIS row's customer in PrivateCompany2.

    = the CSV email + the phone-based fallbacks the bot itself types when PrivateCompany2 rejects
    the CSV email (<cell>@example.net, <cell>@example.com). A previous attempt for the
    same quote may have saved any of these on the customer.
    """
    out: set[str] = set()
    e = str(row_email or "").strip().lower()
    if e not in EMPTY_TOKENS:
        out.add(e)
    d = only_digits(cell)
    if d:
        for dom in FALLBACK_DOMAINS:
            out.add(f"{d}@{dom}")
    return out


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def name_key(full_or_first: object, last: object = "") -> tuple[str, str]:
    """(first, last) normalised: case/accents/punctuation/middle-initials/suffixes ignored."""
    raw = f"{full_or_first or ''} {last or ''}"
    toks = [t for t in re.sub(r"[^a-z ]", " ", _strip_accents(raw).lower()).split() if t not in NAME_SUFFIXES]
    if not toks:
        return ("", "")
    return (toks[0], toks[-1])


def names_match(a: tuple[str, str], b: tuple[str, str]) -> bool:
    if not a[0] or not b[0]:
        return False
    return a == b


@dataclass
class GuardDecision:
    allow: bool
    reason: str
    matched_email: str = ""
    row_emails: list[str] = field(default_factory=list)


def decide_yes(modal_text: str, row_email: object, cell: object) -> GuardDecision:
    """May the bot click Yes on the popup for this row?  Yes only if PrivateCompany2's matched email
    IS one of this row's emails; anything else means a DIFFERENT customer -> do not click."""
    matched = extract_matched_email(modal_text)
    allowed = sorted(allowed_emails_for_row(row_email, cell))
    if not matched:
        return GuardDecision(False, "could not read the matched customer's email from the popup", "", allowed)
    if matched in allowed:
        return GuardDecision(True, "matched email equals this row's email / phone fallback", matched, allowed)
    return GuardDecision(
        False,
        f"matched customer email {matched!r} is not this row's email or phone-fallback email",
        matched,
        allowed,
    )


def contact_prefill_conflict(
    prefill_cell: object, prefill_email: object, row_cell: object, row_email: object
) -> str:
    """Second layer: after Yes, whatever PrivateCompany2 pre-filled on the contact step belongs to the
    existing customer. If it differs from this row, typing over it edits someone else."""
    pc, rc = only_digits(prefill_cell), only_digits(row_cell)
    pe = str(prefill_email or "").strip().lower()
    reasons = []
    if pc and rc and pc != rc:
        reasons.append(f"pre-filled cell {pc} != row cell {rc}")
    if pe and pe not in allowed_emails_for_row(row_email, row_cell):
        reasons.append(f"pre-filled email {pe} not in row emails")
    return "; ".join(reasons)
