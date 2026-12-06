"""QoL helpers: ETA tracker, Complete output publishing, and Fixes workbook."""

from __future__ import annotations

import csv
import math
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from html import unescape
from pathlib import Path

try:
    from command_center.csv_write import CSV_OUTPUT_ENCODING, write_with_retry
except ImportError:
    CSV_OUTPUT_ENCODING = "utf-8"  # type: ignore[misc, assignment]
    write_with_retry = None  # type: ignore[misc, assignment]

# 8.16.12: Complete/Results CSVs are written as Excel "CSV (Comma delimited)":
# cp1252, no BOM, comma, CRLF. Characters cp1252 cannot hold are mapped to
# ASCII look-alikes first, anything left becomes "?".
EXCEL_CSV_ENCODING = "cp1252"
_EXCEL_CSV_CHAR_MAP = str.maketrans({
    "\u2192": "->", "\u2190": "<-", "\u2260": "!=", "\u2264": "<=", "\u2265": ">=",
    "\u2713": "OK", "\u2714": "OK", "\u2717": "X", "\u2718": "X", "\u2026": "...",
    "\u00a0": " ",
})


def excel_csv_text(value):
    if isinstance(value, str):
        return value.translate(_EXCEL_CSV_CHAR_MAP)
    return value


def excel_csv_row(row: dict) -> dict:
    return {k: excel_csv_text(v) for k, v in row.items()}


def open_excel_csv_for_write(path):
    """Open a CSV for writing in Excel 'CSV (Comma delimited)' format."""
    return open(path, "w", newline="", encoding=EXCEL_CSV_ENCODING, errors="replace")


def read_csv_text_any(path) -> str:
    """Read a results CSV written as UTF-8 (with/without BOM) or cp1252."""
    raw = Path(path).read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode(EXCEL_CSV_ENCODING, errors="replace")


FIXES_SHEET_NAME = "Fixes"
RERUN_SHEET_NAME = "Re-run"
AGENT_REPORT_SHEET_NAME = "Agent Report"
INPUT_SHEET_NAME = "Input"
RULES_SHEET_NAME = "Rules"
RERUN_CORRECTION_HEADER = "Correction Needed"
AGENT_QUALITY_LEDGER_NAME = "agent_quality_ledger.csv"

INPUT_TEMPLATE_HEADERS = [
    "Policy Type",
    "Quote ID",
    "Policy Number",
    "Customer First Name",
    "Customer Last Name",
    "Address",
    "Apt/Suite/Unit",
    "Customer Zip Code",
    "City",
    "State",
    "VIN",
    "Mileage",
    "Unit Type",
    "Number of Bedrooms",
    "Number of Bathrooms",
    "Square Footage",
    "Year of Construction",
    "Property Type",
    "Protection",
    "Coverage_DropDown",
    "Term",
    "Deductible",
    "Correct",
    "Cost",
    "Effective Date",
    "Payment Day",
    "Cell Phone",
    "Email",
    "Name On Card",
    "Card Number",
    "Expiration Month",
    "Year",
    "CVV",
    "Payment Type",
    "ACH Source Type",
    "ACH Owner Name",
    "Transit #",
    "Account #",
    "Bank",
]

INPUT_TEMPLATE_SAMPLE_ROWS: list[list[str]] = []  # no sample rows in the showcase copy (header-only template)

RULES_SHEET_LINES = [
    ("NEW CONVERSION BOT — Input template", "", "", ""),
    ("", "", "", ""),
    ("Save the Input sheet as CSV to run in Command Center.", "", "", ""),
    ("Mixed files: set Policy Type = Auto or Home on every row.", "", "", ""),
    ("", "", "", ""),
    ("Column", "Required", "Notes", ""),
    ("Policy Type", "Mixed CSV", "Auto or Home"),
    ("Quote ID", "Yes", "PrivateCompany2 quote id"),
    ("City", "Yes", "Blank City fails Step 1"),
    ("Email", "Recommended", "Invalid email: bot tries CellPhone@example.net then CellPhone@example.com"),
    ("VIN", "Auto", "Duplicate VIN in PrivateCompany2 fails — use unused VIN"),
    ("Name On Card / Card Number / Exp", "Payment", "Required when Payment Type is CC"),
    ("CVV", "Optional", "Blank or 0 in CSV = leave CVV empty on PrivateCompany2 (QoL-N19)"),
    ("Payment Type", "Payment", "CC = Payment Card; ACH / ACH Checking / ACH Savings = bank account on PrivateCompany2 (8.16.16: savings is no longer skipped)"),
    ("ACH Source Type", "ACH", "ACH Checking or ACH Savings - both go through; PrivateCompany2 account type is always Checking (8.16.16). If PrivateCompany2 rejects a savings account it is recorded as payment_not_verified"),
    ("ACH Owner Name", "ACH", "Kept on template; not typed on PrivateCompany2 conversion form"),
    ("Transit # / Account #", "ACH", "Required when Payment Type is ACH (FS-B17: Transit must be 9 digits)"),
    ("Bank", "ACH", "Typed into bank name; blank → Bank"),
    ("", "", "", ""),
    ("Output", "", "", ""),
    ("Complete CSV", "Always", "{input}_Complete.csv includes fix_action on FAIL rows"),
    ("Fixes workbook", "When FAIL or email alert", "{input}_Fixes.xlsx with Re-run + Agent Report sheets"),
]

AGENT_REPORT_FIELDNAMES = [
    "run_date",
    "batch_file",
    "quote_id",
    "customer_name",
    "status",
    "issue_category",
    "issue_detail",
    "sales_agent",
    "sales_manager",
    "sales_email",
    "error_type",
    "error_message",
    "notes",
    "fix_action",
    "rerun_eligible",
    "auto_corrected",
]

PAYMENT_ISSUE_ERROR_TYPES = frozenset(
    {
        "card_not_added",
        "payment_modal_failed",
        "payment_radio_failed",
        "payment_field_failed",
        "payment_finalize_failed",
        "payment_not_verified",
        "invalid_card_number",
    }
)

PROTECTIONS_ISSUE_ERROR_TYPES = frozenset(
    {
        "protections_incomplete",
        "protections_timeout",
        "payment_timeout",
        "step1_timeout",
        "coverage_dropdown",
    }
)

FIXES_FIELDNAMES = [
    "quote_id",
    "loan_id",
    "name",
    "policy_type",
    "status",
    "error_type",
    "error_message",
    "payment_stage",
    "primary_failure",
    "fix_action",
    "rerun_eligible",
    "vin",
    "email_used",
    "notes",
    "worker",
]

EMAIL_FALLBACK_ERROR_TYPE = "email_fallback_used"
# 8.16.10: PrivateCompany2 left City blank (was mislabelled "city_spelling").
CITY_NOT_SET_ERROR_TYPE = "city_not_set"
CITY_ERROR_TYPES = ("city_spelling", CITY_NOT_SET_ERROR_TYPE)
LOAN_ID_CAPTURE_ERROR_TYPE = "loan_id_capture_failed"
WRONG_VIN_ERROR_TYPE = "WRONG VIN"
LOAN_ID_ERROR_TOKEN = "LOAN_ID_ERROR"
_VIN_ILLEGAL_TO_DIGIT = str.maketrans({"O": "0", "I": "1", "Q": "0"})


def normalize_vin_illegal_letters(raw) -> str:
    """VIN never uses O/I/Q — rewrite common letter-for-digit typos (O→0, I→1, Q→0)."""
    vin = re.sub(r"\s+", "", str(raw or "")).strip().upper()
    if not vin:
        return ""
    return vin.translate(_VIN_ILLEGAL_TO_DIGIT)


def _vin_has_illegal_letters(row: dict) -> bool:
    raw = _row_get_ci(row, "VIN", "vin")
    fixed = normalize_vin_illegal_letters(raw)
    return bool(fixed) and fixed != re.sub(r"\s+", "", str(raw or "")).strip().upper()


POSSIBLE_LOAN_ID_RE = re.compile(r"possible_loan_id:\s*(\d+)", re.IGNORECASE)


class LoanIdClaimTracker:
    """Thread-safe set of loan Account #s claimed in this batch (accepted or possible)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claimed: set[str] = set()

    def contains(self, account: str) -> bool:
        acc = str(account or "").strip()
        if not acc:
            return False
        with self._lock:
            return acc in self._claimed

    def claim(self, account: str) -> None:
        """Mark Account # as used (accepted loan_id or possible candidate)."""
        acc = str(account or "").strip()
        if not acc or acc == LOAN_ID_ERROR_TOKEN:
            return
        with self._lock:
            self._claimed.add(acc)

    def try_claim(self, account: str) -> bool:
        """Claim if free. True when newly claimed; False if already taken."""
        acc = str(account or "").strip()
        if not acc or acc == LOAN_ID_ERROR_TOKEN:
            return False
        with self._lock:
            if acc in self._claimed:
                return False
            self._claimed.add(acc)
            return True


def parse_possible_loan_id_from_notes(notes: str) -> str:
    match = POSSIBLE_LOAN_ID_RE.search(str(notes or ""))
    return match.group(1) if match else ""

PAYMENT_PRIMARY_FAILURE_LABELS: dict[str, str] = {
    "payment_page_not_ready": "Payment page did not load",
    "plaid_manual_link": "Plaid add-manually link not clickable",
    "plaid_confirm_modal": "Plaid manual-entry confirm modal failed",
    "plaid_manual_confirm": "Plaid WARNING modal still open (ADD MANUAL PAYMENT METHOD)",
    "payment_card_radio": "Payment Card radio not clickable",
    "payment_ach_radio": "Checking Account radio not clickable",
    "name_on_card": "Name on Card field failed",
    "ach_transit": "Transit # / routing field failed",
    "ach_account": "Account # field failed",
    "ach_bank": "Bank name field failed",
    "ach_account_type": "ACH account type dropdown failed",
    "ach_mailing": "Same as mailing address click failed",
    "ach_frequency": "Monthly payment frequency click failed",
    "card_number": "Card Number field failed",
    "exp_month": "Exp Month field failed",
    "exp_year": "Exp Year field failed",
    "cvv": "CVV field failed",
    "finalize_click": "Finalize button not clickable",
    "payment_not_verified": "Finalize clicked but payment not verified",
    "provide_later_failed": "Provide Later selection failed",
}

PROTECTION_INFORMATION_NEXT_PRIMARY = "protection_information_next"

PAYMENT_PRIMARY_TO_ERROR_TYPE: dict[str, str] = {
    "payment_page_not_ready": "payment_modal_failed",
    "plaid_manual_link": "payment_modal_failed",
    "plaid_confirm_modal": "payment_modal_failed",
    "plaid_manual_confirm": "payment_modal_failed",
    "payment_card_radio": "payment_radio_failed",
    "payment_ach_radio": "payment_radio_failed",
    "name_on_card": "payment_field_failed",
    "ach_transit": "payment_field_failed",
    "ach_account": "payment_field_failed",
    "ach_bank": "payment_field_failed",
    "ach_account_type": "payment_field_failed",
    "ach_mailing": "payment_field_failed",
    "ach_frequency": "payment_field_failed",
    "card_number": "payment_field_failed",
    "exp_month": "payment_field_failed",
    "exp_year": "payment_field_failed",
    "cvv": "payment_field_failed",
    "finalize_click": "payment_finalize_failed",
    "payment_not_verified": "payment_not_verified",
    "provide_later_failed": "payment_not_verified",
}


@dataclass
class PaymentResult:
    ok: bool
    note: str = ""
    payment_stage: str = ""
    primary_failure: str = ""
    error_type: str = ""
    error_message: str = ""


def resolve_payment_error_type(primary_failure: str) -> str:
    key = str(primary_failure or "").strip()
    if not key:
        return "card_not_added"
    return PAYMENT_PRIMARY_TO_ERROR_TYPE.get(key, "card_not_added")


def format_payment_failure_message(primary_failure: str, diag: str = "") -> str:
    label = PAYMENT_PRIMARY_FAILURE_LABELS.get(
        str(primary_failure or "").strip(),
        str(primary_failure or "payment failed").strip(),
    )
    msg = f"Payment failed — {label}"
    extra = str(diag or "").strip()
    if extra:
        msg = f"{msg} ({extra})"
    return msg


def format_payment_failure_note(primary_failure: str) -> str:
    label = PAYMENT_PRIMARY_FAILURE_LABELS.get(
        str(primary_failure or "").strip(),
        str(primary_failure or "payment failed").strip(),
    )
    return f"card not added — {label}"


def build_payment_failure_result(
    payment_stage: str,
    primary_failure: str,
    diag: list[str] | None = None,
) -> PaymentResult:
    diag_text = "; ".join(str(x).strip() for x in (diag or []) if str(x).strip())[:240]
    error_type = resolve_payment_error_type(primary_failure)
    return PaymentResult(
        ok=False,
        note=format_payment_failure_note(primary_failure),
        payment_stage=payment_stage,
        primary_failure=primary_failure,
        error_type=error_type,
        error_message=format_payment_failure_message(primary_failure, diag_text),
    )


def _cvv_placeholder_zero(val) -> bool:
    s = str(val or "").strip().replace(",", "").replace("$", "")
    return s in ("0", "0.0", "0.00", "0.000")


def payment_cvv_from_row(row: dict) -> str | None:
    """Return digits-only CVV to type, or None to omit the PrivateCompany2 CVV field (QoL-N19)."""
    raw = str(row.get("CVV", "") or "").strip()
    if not raw or raw.lower() in ("nan", "none", "null", "nat"):
        return None
    if _cvv_placeholder_zero(raw):
        return None
    digits = _only_digits(raw)
    if not digits or digits.strip("0") == "":
        return None
    return digits

PRIVATECOMPANY2_AUTO_MILEAGE_MAX = 250_000
PRIVATECOMPANY2_STANDARD_FAMILY_MILEAGE_MAX = 240_000
PRIVATECOMPANY2_AUTOPLAN_4_AUTOPLAN3_MILEAGE_MAX = 165_000
PRIVATECOMPANY2_CRITICAL_MILEAGE_MAX = 275_000
MILEAGE_CAP_240K_FAMILIES = frozenset({"ept", "standard"})
MILEAGE_CAP_165K_FAMILIES = frozenset({"autoplan 4", "autoplan3"})
MILEAGE_CAP_CRITICAL_FAMILIES = frozenset({"critical", "critical_plus"})
MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE = "mileage_over_privatecompany2_limit"
PRIVATECOMPANY2_SCHEDULE_RECAST_ERROR_TYPE = "privatecompany2_schedule_recast"
PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE = "privatecompany2_plan_unavailable"
ALREADY_CONVERTED_ERROR_TYPE = "already_converted_active_loan"  # 8.16.18 pre-check
CSV_PREFLIGHT_ERROR_TYPE = "csv_preflight"
CSV_PREFLIGHT_PRIMARY_FAILURE = "csv_preflight"

NON_RERUNNABLE_ERROR_TYPES = frozenset(
    {
        "VIN already exists",
        "duplicate_customer",
        "duplicate_customer_mismatch",
        "credit_inquiry_outdated",
        EMAIL_FALLBACK_ERROR_TYPE,
        LOAN_ID_CAPTURE_ERROR_TYPE,
        MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE,
        PRIVATECOMPANY2_SCHEDULE_RECAST_ERROR_TYPE,
        PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE,
        ALREADY_CONVERTED_ERROR_TYPE,
    }
)

FIX_ACTION_MAP: dict[str, str] = {
    "step1_unknown": (
        "Re-run with workers=1, headless off; check address, email, or duplicate customer on Step 1"
    ),
    "address_validation": "Add Apt/Suite or enable skip-address path; fix address in CSV",
    "duplicate_customer": "Use a different email or resolve duplicate customer in PrivateCompany2",
    "duplicate_customer_mismatch": (
        "PrivateCompany2 matched this quote to a DIFFERENT existing customer - do not re-run as-is; "
        "have PrivateCompany2 admin separate the customer or change the CSV email, then re-run"
    ),
    "credit_auth": "Ensure credit authorization checkbox can be checked (data/permissions)",
    "email_invalid": (
        "Fix Email in CSV; ensure Cell Phone is populated for @example.net fallback, then re-run"
    ),
    "VIN already exists": "Needs new VIN from sales — cannot re-run as-is",
    "coverage_dropdown": "Fix Coverage_DropDown / protection selection in CSV",
    "protections_incomplete": (
        "Re-run; check Cost, Term, and Yes on protections step. "
        "Home: if stuck on Protection Information, ensure #protection_options_next is clicked "
        "(workers=1, headless off)"
    ),
    MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE: (
        "Do NOT re-run — CSV Mileage is over the plan cap "
        "(165,000+ for Autoplan 4 / Autoplan 3; 240,000+ for Autoplan 2 / Autoplan 1; "
        "Critical / Autoplan 5 + must be under 275,000; other Auto over 250,000). "
        "Fix mileage/plan with sales first."
    ),
    PRIVATECOMPANY2_SCHEDULE_RECAST_ERROR_TYPE: (
        "Do NOT re-run — PrivateCompany2 shortened the loan term or raised monthly vs the sheet "
        "(mileage/coverage eligibility). Change plan or miles with sales first."
    ),
    ALREADY_CONVERTED_ERROR_TYPE: (
        "Do NOT re-run — this quote already has an active PrivateCompany2 loan (see Loan Id). "
        "Mark it converted on the tracker."
    ),
    PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE: (
        "Do NOT re-run — PrivateCompany2 did not offer the sheet protection (often high mileage). "
        "Change plan or miles with sales first."
    ),
    "worker_stalled": (
        "Re-run this row — worker stalled or Stop hit mid-quote; do not assume PrivateCompany2 converted it"
    ),
    "protections_timeout": (
        "Re-run on bot v8.10.27+ (Term 35 Auto handled); if still fails, check Cost/Term on protections page"
    ),
    "payment_timeout": "Re-run; check Payment Day and loan term on payment schedule page",
    "step1_timeout": "Re-run with workers=1, headless off; Step 1 field did not appear in time",
    "privatecompany2_logged_out": "Re-run; PrivateCompany2 signed this worker out mid-row (bot re-logs in automatically from 8.16.19)",
    "privatecompany2_login_failed": "Re-run; PrivateCompany2 login did not stick after 3 tries — check the account can sign in",
    "timeout": "Re-run; check hub log for transient Chrome or PrivateCompany2 issue",
    "city_spelling": "Correct city spelling to match PrivateCompany2 dropdown for this zip (see error_message)",
    "city_not_set": (
        "PrivateCompany2 left City blank for this zip after the bot re-queried it with the CSV/zip city "
        "(8.16.10+). Check City + ZIP in the CSV; by hand, pick the Google address suggestion "
        "so PrivateCompany2 fills City, then re-run"
    ),
    "card_not_added": (
        "Re-run row; see payment_stage/primary_failure — often payment page or Plaid modal not ready"
    ),
    "payment_modal_failed": (
        "Re-run with workers=1, headless off; dismiss PrivateCompany2 Plaid WARNING by clicking "
        "ADD MANUAL PAYMENT METHOD (not SEND PLAID) and wait for the overlay to close "
        "before Credit Card / Checking radios"
    ),
    "payment_radio_failed": (
        "Re-run with workers=1, headless off; payment form may not have opened after Plaid modal"
    ),
    "payment_field_failed": (
        "Re-run after verifying the named payment field in CSV (see primary_failure / error_message)"
    ),
    "monthly_payment_exceeds_limit": (
        "Lower Cost or extend Term in CSV so estimated monthly is at or below the cap limited price, then re-run"
    ),
    "payment_schedule_mismatch": (
        "Fix CSV Term (Autoplan 1 finances on 35 mo, not 48); "
        "re-run and confirm payment schedule on screen before Submit"
    ),
    "payment_finalize_failed": (
        "Re-run; Finalize button was not clickable — check payment form state in hub log"
    ),
    "payment_not_verified": (
        "Re-run; Finalize clicked but PrivateCompany2 did not confirm — check hub log and PrivateCompany2 quote state"
    ),
    "invalid_card_number": (
        "Replace Card Number in CSV with a valid PAN (not all zeros), then re-run"
    ),
    "invalid_ach": (
        "Fix Transit # (exactly 9 digits) and Account # in CSV, then re-run"
    ),
    CSV_PREFLIGHT_ERROR_TYPE: (
        "Fix the CSV fields noted in error_message (required columns, Policy Type, etc.), then re-run"
    ),
    "card_not_updated": (
        "Legacy (before 8.16.16): ACH Savings used to be skipped. Savings now goes through on ACH (entered as Checking) - just re-run the row"
    ),
    "loan_id_capture_failed": (
        "Converted — Loan ID not captured; look up in PrivateCompany2 by quote/customer. No re-run."
    ),
    "policy_type": "Set valid Policy Type (Auto or Home) in CSV",
    "credit_inquiry_outdated": "Refresh credit inquiry in PrivateCompany2, then re-run",
    "max_retries": "Re-run; check hub log for transient Chrome or PrivateCompany2 issue",
    WRONG_VIN_ERROR_TYPE: (
        "WRONG VIN — fix VIN in CSV (O vs 0, I vs 1), verify decode in PrivateCompany2, then re-run"
    ),
    "vehicle_details_failed": (
        "WRONG VIN — fix VIN in CSV (O vs 0, I vs 1), verify decode in PrivateCompany2, then re-run"
    ),
    "term_select_failed": (
        "Align CSV Term with PrivateCompany2 product term on protections step, then re-run"
    ),
}

FIX_ACTION_FALLBACK = "Read error_message, fix input data, then re-run"

INPUT_CSV_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
OPERATOR_MESSAGE_MAX_LEN = 480


def truncate_operator_message(msg: str, limit: int = OPERATOR_MESSAGE_MAX_LEN) -> str:
    s = re.sub(r"\s+", " ", str(msg or "")).strip()
    if len(s) <= limit:
        return s
    return s[: max(0, limit - 1)] + "…"


def classify_privatecompany2_page_dump(raw: str) -> tuple[str, str]:
    """QoL-N35: short operator error from a PrivateCompany2 page text dump."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not text:
        return "step1_unknown", "PrivateCompany2 blocked on Step 1 (no detail captured)"

    low = text.lower()
    issues: list[str] = []

    vin_decode = (
        "problem with the vehicle details" in low
        or "did not decode" in low
        or "vin is invalid" in low
        or "invalid vin" in low
        or "wrong vin" in low
    )
    if vin_decode:
        issues.append("WRONG VIN — did not decode; check O/0, I/1, and typos in CSV VIN")

    field_labels = (
        "Vehicle Make",
        "Vehicle Model",
        "Vehicle Year",
        "Vehicle In-Service Date",
        "Customer City",
        "City",
        "Customer Zip",
        "Email",
        "Customer First Name",
        "Customer Last Name",
    )
    for label in field_labels:
        pat = rf"{re.escape(label)}\s+([^.;]+(?:\([^)]+\))?[^.;]*)"
        for match in re.finditer(pat, text, re.I):
            frag = match.group(1).strip()
            if not frag:
                continue
            frag_low = frag.lower()
            if any(
                k in frag_low
                for k in (
                    "can't",
                    "cannot",
                    "too short",
                    "blank",
                    "wrong length",
                    "not a number",
                    "invalid",
                )
            ):
                bit = f"{label}: {frag}"
                if bit not in issues:
                    issues.append(bit)

    if "coverage_dropdown" in low or "coverage_dropdown required" in low:
        issues.append("Coverage_DropDown could not be selected on Home protections")

    if issues:
        et = WRONG_VIN_ERROR_TYPE if vin_decode else "step1_field_error"
        return et, truncate_operator_message("; ".join(dict.fromkeys(issues)))

    if "vin already exists" in low:
        return "VIN already exists", "VIN already exists on an account in PrivateCompany2"

    if len(text) > OPERATOR_MESSAGE_MAX_LEN:
        if vin_decode:
            return (
                WRONG_VIN_ERROR_TYPE,
                "WRONG VIN — re-run headless off and check VIN decode in PrivateCompany2",
            )
        return "RuntimeError", truncate_operator_message(text)

    return "RuntimeError", text


def read_conversion_input_csv(csv_path: Path | str):
    """Load bot input CSV; try UTF-8 then Windows encodings (QoL-N36)."""
    import pandas as pd

    path = Path(csv_path)
    if not path.is_file():
        raise FileNotFoundError(f"CSV not found: {path}")
    last_decode: Exception | None = None
    last_other: Exception | None = None
    for enc in INPUT_CSV_ENCODINGS:
        try:
            df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding=enc)
            return df, enc
        except UnicodeDecodeError as exc:
            last_decode = exc
        except Exception as exc:  # noqa: BLE001
            last_other = exc
            break
    msg = (
        "CSV is not readable as UTF-8 or Windows text (cp1252). "
        "Use {input}_Rerun.csv from Fixes or save as CSV UTF-8."
    )
    if last_other is not None:
        raise ValueError(f"{msg} ({last_other})") from last_other
    raise ValueError(msg) from last_decode


def write_bot_input_csv(
    dest: Path,
    fieldnames: list[str],
    rows: list[dict[str, str]] | list[list[str]],
) -> Path:
    """Write conversion input CSV as UTF-8 without BOM (QoL-N36, QoL-CC1)."""
    dest = Path(dest)

    def _write() -> None:
        with dest.open("w", newline="", encoding=CSV_OUTPUT_ENCODING) as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                if isinstance(row, dict):
                    writer.writerow({k: str(row.get(k, "") or "") for k in fieldnames})
                else:
                    writer.writerow(dict(zip(fieldnames, row)))

    if write_with_retry is not None:
        write_with_retry(_write)
    else:
        _write()
    return dest


def publish_rerun_input_csv(
    input_path: Path,
    rerun_failures: list[dict],
    *,
    input_index: dict[str, dict] | None = None,
    cc_index: dict[str, dict] | None = None,
    auto_open: bool = True,
) -> Path | None:
    """Write {input_stem}_Rerun.csv — INPUT_TEMPLATE_HEADERS only, UTF-8 no BOM."""
    if not rerun_failures:
        return None
    cc_index = cc_index or {}
    input_index = input_index or _load_input_by_quote_id(input_path)
    data_rows: list[list[str]] = []
    for fail_row in rerun_failures:
        full = _build_rerun_input_row(fail_row, cc_index, input_index)
        data_rows.append(full[: len(INPUT_TEMPLATE_HEADERS)])
    dest = input_path.with_name(f"{input_path.stem}_Rerun.csv")
    write_bot_input_csv(dest, list(INPUT_TEMPLATE_HEADERS), data_rows)
    if auto_open:
        try:
            os.startfile(dest)
        except OSError:
            pass
    return dest


def format_email_fallback_error_message(csv_email: str, used_email: str) -> str:
    return f"CSV Email '{csv_email}' rejected by PrivateCompany2; used {used_email}"


def format_email_fallback_note(csv_email: str, used_email: str) -> str:
    return f"email fallback: {csv_email} → {used_email}"


def format_loan_id_capture_error_message(capture_note: str) -> str:
    note = str(capture_note or "").strip()
    if note:
        return f"Conversion succeeded but Loan ID was not captured — {note}"
    return "Conversion succeeded but Loan ID was not captured after successful finalize"


def resolve_loan_id_capture_fix_action(
    quote_id: str = "",
    capture_note: str = "",
    possible_loan_id: str = "",
) -> str:
    quote_part = f"quote {quote_id}. " if str(quote_id or "").strip() else ""
    possible = str(possible_loan_id or "").strip() or parse_possible_loan_id_from_notes(
        capture_note
    )
    if possible:
        return (
            f"Converted — {quote_part}Loan ID not captured. "
            f"Possible loan: {possible} — verify every field in PrivateCompany2 (including Products coverage) before using. No re-run."
        )
    detail = str(capture_note or "").strip()
    if detail:
        return (
            f"Converted — {quote_part}Loan ID not captured ({detail}). "
            "Look up account in PrivateCompany2. No re-run."
        )
    return (
        f"Converted — {quote_part}Loan ID not captured. "
        "Look up account in PrivateCompany2. No re-run."
    )


def resolve_loan_id_capture_fix_action_from_row(row: dict) -> str:
    notes = str(row.get("notes") or "").strip()
    error_message = str(row.get("error_message") or "").strip()
    return resolve_loan_id_capture_fix_action(
        str(row.get("quote_id") or "").strip(),
        notes or error_message,
        parse_possible_loan_id_from_notes(notes) or parse_possible_loan_id_from_notes(error_message),
    )


def resolve_email_fallback_fix_action(
    csv_email: str,
    used_email: str,
    loan_id: str = "",
) -> str:
    loan_part = f"loan {loan_id}. " if str(loan_id or "").strip() else ""
    return (
        f"Converted — {loan_part}Fix source Email '{csv_email}' "
        f"(PrivateCompany2 rejected; used {used_email}). No re-run."
    )


def resolve_email_fallback_fix_action_from_row(row: dict) -> str:
    error_message = str(row.get("error_message") or "")
    csv_email = ""
    used_email = str(row.get("email_used") or "").strip()
    prefix = "CSV Email '"
    if prefix in error_message:
        rest = error_message.split(prefix, 1)[1]
        if "' rejected by PrivateCompany2; used " in rest:
            csv_email, _, used_part = rest.partition("' rejected by PrivateCompany2; used ")
            used_email = used_part.strip() or used_email
    return resolve_email_fallback_fix_action(
        csv_email,
        used_email,
        str(row.get("loan_id") or "").strip(),
    )


def is_rerun_eligible(error_type: str) -> bool:
    return str(error_type or "").strip() not in NON_RERUNNABLE_ERROR_TYPES


def resolve_live_autofix_retry_enabled(explicit: bool | None = None) -> bool:
    """QoL-N23: default ON; disable via [AUTOFIX] live_retry = no in config.txt."""
    if explicit is not None:
        return bool(explicit)
    try:
        from configparser import ConfigParser

        from privatecompany2_combined_conversion import find_config_path

        cfg_path = find_config_path()
        if not cfg_path:
            return True
        cfg = ConfigParser()
        cfg.read(cfg_path)
        if cfg.has_section("AUTOFIX") and cfg.has_option("AUTOFIX", "live_retry"):
            val = cfg.get("AUTOFIX", "live_retry").strip().lower()
            return val in ("yes", "true", "1", "on")
    except Exception:
        pass
    return True


def _step1_error_autofixable(error_type: str, error_message: str) -> bool:
    from privatecompany2_combined_conversion import _is_postal_code_pushback

    et = str(error_type or "").strip()
    em = str(error_message or "").lower()
    if et != "step1_field_error":
        return False
    if "city" in em and "blank" in em:
        return True
    if "city" in em:
        return True
    return _is_postal_code_pushback(error_message)


def _row_has_autofix_email_fallback(row: dict) -> bool:
    cell = _only_digits(_row_get_ci(row, "Cell Phone", "Mobile", "CellPhone"))
    return bool(cell)


PRIVATECOMPANY_FALLBACK_DOMAIN = "example.net"
PRIVATECOMPANY_FULL_FALLBACK_DOMAIN = "example.com"


def cell_phone_fallback_emails(cell: str) -> list[str]:
    """QoL-N25: ordered fallback chain — example.net first, example.com second."""
    digits = _only_digits(cell)
    if not digits:
        return []
    return [f"{digits}@{PRIVATECOMPANY_FALLBACK_DOMAIN}", f"{digits}@{PRIVATECOMPANY_FULL_FALLBACK_DOMAIN}"]


def next_cell_phone_fallback_email(
    cell: str,
    *,
    current_email: str = "",
    csv_email: str = "",
) -> str | None:
    """Next phone-based email after current/csv value; None when chain exhausted."""
    chain = cell_phone_fallback_emails(cell)
    if not chain:
        return None
    cur = str(current_email or "").strip().lower()
    if not cur:
        return chain[0]
    if cur.endswith(f"@{PRIVATECOMPANY_FULL_FALLBACK_DOMAIN}"):
        return None
    if cur.endswith(f"@{PRIVATECOMPANY_FALLBACK_DOMAIN}"):
        return chain[1] if len(chain) > 1 else None
    return chain[0]


def _payment_error_email_fixable(error_type: str, error_message: str) -> bool:
    et = str(error_type or "").strip()
    em = str(error_message or "").lower()
    if et not in ("payment_radio_failed", "email_invalid"):
        return False
    return "email" in em and ("invalid" in em or "did you mean" in em)


def _row_city_autofix_possible(row: dict) -> bool:
    city = _row_get_ci(row, "City")
    zip_code = _row_get_ci(row, "Customer Zip Code", "Zip")
    if city and _lookup_city_from_zip(zip_code):
        return True
    if not city and _lookup_city_from_zip(zip_code):
        return True
    return bool(_lookup_city_from_zip(zip_code))


def is_live_autofix_eligible(
    error_type: str,
    error_message: str,
    row: dict,
    *,
    reached_payment: bool = False,
    data_fix_attempted: bool = False,
    live_retry_enabled: bool = True,
    email_used: str = "",
) -> bool:
    if not live_retry_enabled or data_fix_attempted:
        return False
    et = str(error_type or "").strip()
    if not is_rerun_eligible(et):
        return False
    if et == MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE:
        return False
    if et == "protections_incomplete":
        return True
    if et == "payment_radio_failed" and _payment_error_email_fixable(et, error_message):
        cell = _only_digits(_row_get_ci(row, "Cell Phone", "Mobile", "CellPhone"))
        if not cell:
            return False
        return (
            next_cell_phone_fallback_email(
                cell,
                current_email=email_used or str(row.get("Email") or ""),
                csv_email=str(row.get("Email") or ""),
            )
            is not None
        )
    # QoL-N25: one full-row retry with longer payment waits (process_row sets _payment_live_retry).
    if et == "payment_radio_failed" and not _payment_error_email_fixable(
        et, error_message
    ):
        return True
    if et == "payment_modal_failed":
        return True
    if reached_payment:
        return False
    if et in PAYMENT_ISSUE_ERROR_TYPES or et in PROTECTIONS_ISSUE_ERROR_TYPES:
        return False
    if et in CITY_ERROR_TYPES:
        return _row_city_autofix_possible(row)
    if et == "email_invalid":
        return _row_has_autofix_email_fallback(row)
    if et == "step1_field_error":
        return _step1_error_autofixable(et, error_message) and _row_city_autofix_possible(row)
    if et in (WRONG_VIN_ERROR_TYPE, "vehicle_details_failed"):
        return _vin_has_illegal_letters(row)
    return False


def apply_pre_attempt_row_normalization(row: dict) -> list[str]:
    """Normalize fixable input before first PrivateCompany2 attempt (QoL-N23)."""
    from privatecompany2_combined_conversion import normalize_customer_first_name, normalize_us_zip

    notes: list[str] = []
    for key in ("Customer First Name", "Customer Last Name"):
        raw = str(row.get(key) or "")
        trimmed = re.sub(r"\s+", " ", raw).strip()
        if trimmed != raw:
            row[key] = trimmed
            notes.append(f"Trimmed spaces in {key}")
    raw_first = str(row.get("Customer First Name") or "")
    fixed_first = normalize_customer_first_name(raw_first)
    if fixed_first != raw_first.strip():
        row["Customer First Name"] = fixed_first
        notes.append(f"First name '{raw_first.strip()}' → '{fixed_first}'")
    raw_zip = str(row.get("Customer Zip Code") or "")
    fixed_zip = normalize_us_zip(raw_zip)
    if fixed_zip and fixed_zip != raw_zip.strip():
        row["Customer Zip Code"] = fixed_zip
        notes.append(f"Zip '{raw_zip.strip()}' → '{fixed_zip}'")
    email = str(row.get("Email") or "").strip()
    if email.endswith("@gmai.com"):
        row["Email"] = email.replace("@gmai.com", "@gmail.com")
        notes.append("Fixed email typo @gmai.com → @gmail.com")
    raw_vin = _row_get_ci(row, "VIN", "vin")
    fixed_vin = normalize_vin_illegal_letters(raw_vin)
    raw_vin_cmp = re.sub(r"\s+", "", str(raw_vin or "")).strip().upper()
    if fixed_vin and fixed_vin != raw_vin_cmp:
        row["VIN"] = fixed_vin
        notes.append(f"VIN '{raw_vin_cmp}' → '{fixed_vin}' (O→0 / I→1 / Q→0)")
    return notes


def _mutate_row_corrections(
    row: dict,
    fail_row: dict,
    cc_index: dict[str, dict],
) -> list[str]:
    """Apply known input fixes in place; return human-readable correction notes."""
    from privatecompany2_combined_conversion import normalize_customer_first_name, normalize_us_zip

    notes: list[str] = []
    qid = str(fail_row.get("quote_id") or "").strip()
    error_type = str(fail_row.get("error_type") or "").strip()
    error_message = str(fail_row.get("error_message") or "").lower()
    cc = cc_index.get(qid, {})

    policy_type = str(fail_row.get("policy_type") or "").strip()
    if policy_type:
        row["Policy Type"] = policy_type[:1].upper() + policy_type[1:].lower()

    raw_first = str(row.get("Customer First Name") or "")
    fixed_first = normalize_customer_first_name(raw_first)
    if fixed_first != raw_first.strip():
        row["Customer First Name"] = fixed_first
        notes.append(f"First name '{raw_first.strip()}' → '{fixed_first}'")

    raw_zip = str(row.get("Customer Zip Code") or "")
    fixed_zip = normalize_us_zip(raw_zip)
    if fixed_zip and fixed_zip != raw_zip.strip():
        row["Customer Zip Code"] = fixed_zip
        notes.append(f"Zip '{raw_zip.strip()}' → '{fixed_zip}'")

    email = _suggest_email_correction(row.get("Email", "") or str(fail_row.get("email_used") or ""))
    if email:
        row["Email"] = email
    if str(row.get("Email") or "").endswith("@gmai.com"):
        row["Email"] = str(row["Email"]).replace("@gmai.com", "@gmail.com")
        notes.append("Fixed email typo @gmai.com → @gmail.com")

    cell = _only_digits(str(row.get("Cell Phone") or ""))
    if not cell and "@" in str(row.get("Email") or ""):
        local, _, domain = str(row["Email"]).partition("@")
        if local.isdigit() and domain.lower() in ("example.net", "example.com"):
            cell = local
            row["Cell Phone"] = cell

    if error_type in ("email_invalid", "payment_radio_failed") and _payment_error_email_fixable(
        error_type, error_message
    ):
        if cell:
            next_em = next_cell_phone_fallback_email(
                cell,
                current_email=str(fail_row.get("email_used") or row.get("Email") or ""),
                csv_email=str(row.get("Email") or ""),
            )
            if next_em:
                row["Email"] = next_em
                notes.append(f"Set Email to {next_em} fallback")
    elif error_type == "email_invalid":
        if cell:
            next_em = next_cell_phone_fallback_email(
                cell,
                current_email=str(fail_row.get("email_used") or row.get("Email") or ""),
                csv_email=str(row.get("Email") or ""),
            )
            if next_em:
                row["Email"] = next_em
                notes.append(f"Set Email to {next_em} fallback")

    city = str(row.get("City") or "").strip()
    if error_type in CITY_ERROR_TYPES or (
        error_type == "step1_field_error" and ("city" in error_message or "postal code" in error_message)
    ):
        inferred = _lookup_city_from_zip(row.get("Customer Zip Code", ""))
        if inferred and inferred != city:
            row["City"] = inferred
            notes.append(f"City spelling → '{inferred}' (from zip lookup)")
        elif not city and inferred:
            row["City"] = inferred
            notes.append(f"Filled City from zip ({inferred})")
    elif not city or (error_type == "step1_field_error" and "city" in error_message):
        inferred = _lookup_city_from_zip(row.get("Customer Zip Code", ""))
        if inferred:
            row["City"] = inferred
            notes.append(f"Filled City from zip ({inferred})")

    raw_vin = _row_get_ci(row, "VIN", "vin")
    fixed_vin = normalize_vin_illegal_letters(raw_vin)
    raw_vin_cmp = re.sub(r"\s+", "", str(raw_vin or "")).strip().upper()
    if fixed_vin and fixed_vin != raw_vin_cmp:
        row["VIN"] = fixed_vin
        notes.append(f"VIN '{raw_vin_cmp}' → '{fixed_vin}' (O→0 / I→1 / Q→0)")

    if error_type == "VIN already exists":
        notes.append("Needs new VIN from sales — cannot re-run as-is")

    for src, dest in (
        ("name_on_card", "Name On Card"),
        ("card_number", "Card Number"),
        ("exp_month", "Expiration Month"),
        ("exp_year", "Year"),
    ):
        if not str(row.get(dest) or "").strip() and cc.get(src):
            row[dest] = str(cc[src])

    return notes


def apply_privatecompany1_row_corrections(
    row: dict,
    error_type: str,
    error_message: str = "",
    *,
    email_used: str = "",
) -> list[str]:
    """Live retry corrections (QoL-N23) — mutates row, returns actionable notes only."""
    fail_row = {
        "error_type": error_type,
        "error_message": error_message,
        "email_used": email_used,
    }
    before = {k: row.get(k) for k in ("City", "Email", "Customer First Name", "Customer Zip Code")}
    notes = _mutate_row_corrections(row, fail_row, {})
    actionable = [
        n
        for n in notes
        if "cannot re-run" not in n.lower()
        and not n.lower().startswith("re-run with")
        and "fix email and ensure" not in n.lower()
    ]
    if not actionable:
        changed = any(before.get(k) != row.get(k) for k in before)
        if changed:
            actionable = ["Applied inline field corrections"]
    return actionable


def resolve_fix_action(error_type: str, error_message: str = "") -> str:
    """Operator-facing fix hint from error_type and optional error_message."""
    et = str(error_type or "").strip()
    em = str(error_message or "").strip()
    em_low = em.lower()

    if et in CITY_ERROR_TYPES:
        return FIX_ACTION_MAP[et]

    if et == "step1_field_error":
        if "city" in em_low and "blank" in em_low:
            return "Fill City in input CSV for this quote_id, then re-run"
        if em:
            return f"Fix the Step 1 field shown in error_message ({em}), then re-run"
        return "Fix Step 1 field errors in CSV, then re-run"

    if et == EMAIL_FALLBACK_ERROR_TYPE:
        return "Fix source Email in sales data (conversion succeeded — see error_message). No re-run."

    if et == LOAN_ID_CAPTURE_ERROR_TYPE:
        return FIX_ACTION_MAP[LOAN_ID_CAPTURE_ERROR_TYPE]

    if et in FIX_ACTION_MAP:
        return FIX_ACTION_MAP[et]

    if et == "TimeoutException":
        return FIX_ACTION_MAP["timeout"]

    if em:
        return f"{FIX_ACTION_FALLBACK} ({truncate_operator_message(em, 120)})"
    return FIX_ACTION_FALLBACK


def _read_result_rows(results_path: Path) -> list[dict]:
    import io as _io
    return list(csv.DictReader(_io.StringIO(read_csv_text_any(results_path), newline="")))


_FAIL_STATUSES = frozenset({"FAIL", "Failed", "failed", "error"})


def _fail_rows(rows: list[dict]) -> list[dict]:
    return _rerun_failure_rows(rows)


def _fixes_workbook_rows(rows: list[dict]) -> list[dict]:
    """All outcome rows for the Fixes tab (SUCCESS + FAIL + alerts)."""
    return list(rows)


def _rerun_failure_rows(rows: list[dict]) -> list[dict]:
    """FAIL rows eligible for the Input re-run sheet only."""
    return [
        row
        for row in rows
        if str(row.get("status") or "").strip() in _FAIL_STATUSES
        and is_rerun_eligible(str(row.get("error_type") or ""))
    ]


def _should_publish_fixes_workbook(rows: list[dict]) -> bool:
    for row in rows:
        status = str(row.get("status") or "").strip()
        error_type = str(row.get("error_type") or "").strip()
        if status in _FAIL_STATUSES:
            return True
        if status == "SUCCESS" and error_type == EMAIL_FALLBACK_ERROR_TYPE:
            return True
        if status == "SUCCESS" and error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
            return True
    return False


def count_email_fallback_alerts(rows: list[dict]) -> int:
    return sum(
        1
        for row in rows
        if str(row.get("status") or "").strip() == "SUCCESS"
        and str(row.get("error_type") or "").strip() == EMAIL_FALLBACK_ERROR_TYPE
    )


def count_loan_id_capture_alerts(rows: list[dict]) -> int:
    return sum(
        1
        for row in rows
        if str(row.get("status") or "").strip() == "SUCCESS"
        and str(row.get("error_type") or "").strip() == LOAN_ID_CAPTURE_ERROR_TYPE
    )


def flag_duplicate_loan_ids_in_batch(rows: list[dict]) -> tuple[list[dict], int]:
    """QoL-N24: append notes when SUCCESS rows share loan_id across different quote_ids."""
    from collections import defaultdict

    by_loan: dict[str, list[int]] = defaultdict(list)
    for idx, row in enumerate(rows):
        lid = str(row.get("loan_id") or "").strip()
        qid = str(row.get("quote_id") or "").strip()
        if (
            str(row.get("status") or "").strip() == "SUCCESS"
            and lid
            and lid != LOAN_ID_ERROR_TOKEN
            and qid
        ):
            by_loan[lid].append(idx)

    warning_rows = 0
    for lid, indices in by_loan.items():
        qids = {str(rows[i].get("quote_id") or "").strip() for i in indices}
        if len(qids) <= 1:
            continue
        warning_rows += len(qids)
        warn = f"loan_id_duplicate_batch_warning: {lid} shared by {len(qids)} quotes"
        for i in indices:
            notes = str(rows[i].get("notes") or "").strip()
            if "loan_id_duplicate_batch_warning" not in notes:
                rows[i]["notes"] = f"{notes}; {warn}".strip("; ") if notes else warn
    return rows, warning_rows


def apply_batch_loan_id_duplicate_warnings(results_path: Path) -> int:
    """Rewrite Complete CSV with QoL-N24 duplicate loan_id warnings in notes."""
    rows = _read_result_rows(results_path)
    if not rows:
        return 0
    flagged, count = flag_duplicate_loan_ids_in_batch(rows)
    if count <= 0:
        return 0
    fieldnames = list(flagged[0].keys())

    def _write() -> None:
        with open(results_path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in flagged:
                writer.writerow({k: row.get(k, "") for k in fieldnames})

    if write_with_retry is not None:
        write_with_retry(_write)
    else:
        _write()
    return count


def _fixes_row(row: dict) -> dict:
    status = str(row.get("status") or "").strip()
    error_type = str(row.get("error_type") or "").strip()
    error_message = str(row.get("error_message") or "").strip()
    fix_action = str(row.get("fix_action") or "").strip()
    loan_id = str(row.get("loan_id") or "").strip()
    if not fix_action:
        if error_type == EMAIL_FALLBACK_ERROR_TYPE:
            fix_action = resolve_email_fallback_fix_action_from_row(row)
        elif error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
            fix_action = resolve_loan_id_capture_fix_action_from_row(row)
        elif status == "SUCCESS":
            fix_action = f"Converted — loan {loan_id}" if loan_id else "Converted"
        else:
            fix_action = resolve_fix_action(error_type, error_message)
    if status in ("SUCCESS", "INCOMPLETE"):
        rerun = "no"
    else:
        rerun = "yes" if is_rerun_eligible(error_type) else "no"
    out: dict = {}
    for key in FIXES_FIELDNAMES:
        if key == "fix_action":
            out[key] = fix_action
        elif key == "rerun_eligible":
            out[key] = rerun
        elif key == "worker":
            out[key] = row.get(key, "")
        else:
            out[key] = str(row.get(key) or "").strip()
    return out


def _strip_excel_number(value: str) -> str:
    text = str(value or "").strip()
    if text.startswith('="') and text.endswith('"'):
        return text[2:-1]
    return text.replace('=""', "").replace('="', "").replace('"', "")

def normalize_complete_id_value(value) -> str:
    """Strip Excel text prefixes from QuoteId/LoanId for Complete/Results export.

    Removes leading apostrophes (Excel text prefix) and ="digits" wrappers so
    IDs export as plain values. Keeps LOAN_ID_ERROR and non-digit tokens as-is.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if text == LOAN_ID_ERROR_TOKEN:
        return text
    while text.startswith("'"):
        text = text[1:].strip()
    text = _strip_excel_number(text).strip()
    while text.startswith("'"):
        text = text[1:].strip()
    return text


def coerce_complete_id_for_export(value):
    """Return int for all-digit QuoteId/LoanId; else normalized plain string.

    Writing ints into the Complete CSV (and xlsx) keeps Excel from treating the
    cell as text (formula-bar apostrophe / left-aligned text that breaks PCA
    Effective Date formulas).
    """
    text = normalize_complete_id_value(value)
    if not text:
        return ""
    if text == LOAN_ID_ERROR_TOKEN:
        return text
    if text.isdigit():
        try:
            return int(text)
        except ValueError:
            return text
    return text


def write_complete_xlsx_from_csv(csv_path: Path, xlsx_path: Path | None = None) -> Path | None:
    """Write Complete/Incomplete xlsx beside the CSV with numeric QuoteId/LoanId."""
    csv_path = Path(csv_path)
    if not csv_path.is_file():
        return None
    dest = Path(xlsx_path) if xlsx_path else csv_path.with_suffix(".xlsx")
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        return None
    rows = _read_result_rows(csv_path)
    if not rows:
        # still write header-only workbook from CSV header
        import csv as _csv
        import io as _io
        with _io.StringIO(read_csv_text_any(csv_path), newline="") as fh:
            reader = _csv.reader(fh)
            try:
                fieldnames = next(reader)
            except StopIteration:
                return None
        rows = []
    else:
        fieldnames = list(rows[0].keys())
    id_keys = {"quote_id", "loan_id", "quoteid", "loanid"}
    wb = Workbook()
    ws = wb.active
    ws.title = "Combined" if "Combined" in csv_path.stem else "Results"
    ws.append(fieldnames)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        out = []
        for key in fieldnames:
            raw = row.get(key, "")
            if str(key).strip().lower().replace(" ", "_") in id_keys or str(key).strip().lower() in (
                "quote_id",
                "loan_id",
                "quoteid",
                "loanid",
            ):
                out.append(coerce_complete_id_for_export(raw))
            else:
                out.append("" if raw is None else raw)
        ws.append(out)
    # Ensure id columns are General (not text @)
    lower_headers = [str(h).strip().lower().replace(" ", "_") for h in fieldnames]
    for col_idx, header in enumerate(lower_headers, start=1):
        if header in ("quote_id", "loan_id", "quoteid", "loanid"):
            for row_idx in range(2, ws.max_row + 1):
                cell = ws.cell(row=row_idx, column=col_idx)
                if isinstance(cell.value, str):
                    coerced = coerce_complete_id_for_export(cell.value)
                    cell.value = coerced
                cell.number_format = "General"
    ws.freeze_panes = "A2"
    _autosize_sheet(ws, fieldnames)

    def _save() -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        wb.save(dest)

    if write_with_retry is not None:
        write_with_retry(_save)
    else:
        _save()
    return dest



def _split_customer_name(name: str) -> tuple[str, str]:
    raw = str(name or "").strip()
    if not raw:
        return "", ""
    if "/" in raw:
        parts = [p.strip() for p in raw.split("/", 1)]
        first = parts[0].split()[0] if parts[0] else ""
        last = parts[1].split()[0] if len(parts) > 1 and parts[1] else ""
        return first, last
    bits = raw.split()
    if len(bits) == 1:
        return bits[0], ""
    return bits[0], " ".join(bits[1:])


def _suggest_email_correction(email: str) -> str:
    em = str(email or "").strip()
    if em.endswith("@gmai.com"):
        return em.replace("@gmai.com", "@gmail.com")
    return em


def _load_cc_scrub_index(cc_path: Path) -> dict[str, dict]:
    index: dict[str, dict] = {}
    if not cc_path.is_file():
        return index
    with open(cc_path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            if str(row.get("Payment Type") or "").strip().upper() != "CC":
                continue
            qid = str(row.get("QuoteId") or "").strip()
            if not qid or qid in index:
                continue
            index[qid] = {
                "name_on_card": str(row.get("CC Owner Name") or "").strip(),
                "card_number": _strip_excel_number(row.get("Card Number", "")),
                "exp_month": str(row.get("Expire Month") or "").strip(),
                "exp_year": str(row.get("Expire Year") or "").strip(),
            }
    return index


def _style_rules_sheet(ws, rules_lines: list[tuple[str, ...]]) -> None:
    from openpyxl.styles import Font, PatternFill

    header_font = Font(bold=True)
    section_font = Font(bold=True, size=12)
    section_fill = PatternFill("solid", fgColor="E8F4EA")
    for row_idx, line in enumerate(rules_lines, start=1):
        is_section = row_idx == 1
        is_table_header = line[0] == "Column"
        for col_idx, value in enumerate(line, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            if is_section:
                cell.font = section_font
                cell.fill = section_fill
            elif is_table_header:
                cell.font = header_font


def _autosize_sheet(ws, headers: list[str], *, max_width: int = 60) -> None:
    from openpyxl.utils import get_column_letter

    for col_idx, header in enumerate(headers, start=1):
        letter = get_column_letter(col_idx)
        width = max(len(header), 10)
        for row_idx in range(2, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is not None:
                width = max(width, min(len(str(val)), max_width))
        ws.column_dimensions[letter].width = width + 2


def _build_input_sheet(ws, *, include_correction: bool = False) -> list[str]:
    from openpyxl.styles import Font

    headers = list(INPUT_TEMPLATE_HEADERS)
    if include_correction:
        headers.append(RERUN_CORRECTION_HEADER)
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for sample in INPUT_TEMPLATE_SAMPLE_ROWS:
        ws.append(list(sample) + ([""] if include_correction else []))
    ws.freeze_panes = "A2"
    _autosize_sheet(ws, headers)
    return headers


def generate_input_template_xlsx(output_path: Path) -> Path:
    """Write official NEW CONVERSION BOT input_template.xlsx (Input + Rules sheets)."""
    from openpyxl import Workbook

    wb = Workbook()
    ws_in = wb.active
    ws_in.title = INPUT_SHEET_NAME
    _build_input_sheet(ws_in, include_correction=False)

    ws_rules = wb.create_sheet(RULES_SHEET_NAME)
    for line in RULES_SHEET_LINES:
        padded = list(line) + [""] * (4 - len(line))
        ws_rules.append(padded[:4])
    _style_rules_sheet(ws_rules, RULES_SHEET_LINES)
    ws_rules.freeze_panes = "A5"

    output_path.parent.mkdir(parents=True, exist_ok=True)

    def _save() -> None:
        wb.save(output_path)

    if write_with_retry is not None:
        write_with_retry(_save)
    else:
        _save()
    return output_path


def _row_get_ci(row: dict, *names: str) -> str:
    if not row:
        return ""
    for name in names:
        if name in row and row[name] not in (None, ""):
            return str(row[name]).strip()
    lower_map = {str(k).strip().lower(): k for k in row.keys()}
    for name in names:
        key = lower_map.get(str(name).strip().lower())
        if key is not None and row[key] not in (None, ""):
            return str(row[key]).strip()
    return ""


def _only_digits(value: str) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


_EXCEL_SCIENTIFIC_RE = re.compile(r"[eE][+\-]?\d+$")


def _excel_corrupted_payment_raw(raw) -> bool:
    """FS-B17: Excel often destroys long ACH/card numbers as scientific notation."""
    text = _strip_excel_number(str(raw or "").strip())
    if not text:
        return False
    if _EXCEL_SCIENTIFIC_RE.search(text):
        return True
    if re.fullmatch(r"\d+\.\d+", text):
        return True
    return False


def validate_payment_field_not_excel_corrupted(field_label: str, raw) -> str | None:
    text = str(raw or "").strip()
    if not text or text in ("0", "nan"):
        return None
    if _excel_corrupted_payment_raw(text):
        return (
            f"{field_label} looks like Excel scientific notation or a corrupted number "
            f"('{text}') — save Transit # / Account # / Card Number as text before running "
            "(use Fixes Rerun CSV or =\"full-digits\" in Excel)"
        )
    return None


def format_excel_text_csv_value(value: str) -> str:
    """Write long numeric payment fields so Excel will not convert them on open."""
    text = _strip_excel_number(str(value or "").strip())
    if not text or text == "0":
        return text
    if text.startswith('="') and text.endswith('"'):
        return text
    digits = _only_digits(text)
    if digits and len(digits) >= 9 and not _excel_corrupted_payment_raw(text):
        return f'="{digits}"'
    return text


def validate_card_number_csv(raw) -> str | None:
    """FS-B17: reject all-zero Card Number placeholders before PrivateCompany2 entry.

    Returns an operator-facing error message, or None when the card is blank or valid.
    """
    text = str(raw or "").strip()
    if not text or text.lower() in ("nan", "none", "null", "nat"):
        return None
    excel_err = validate_payment_field_not_excel_corrupted("Card Number", text)
    if excel_err:
        return excel_err
    digits = _only_digits(_strip_excel_number(text))
    if not digits:
        return None
    if set(digits) == {"0"}:
        return f"Card Number is all zeros ('{text}') — fix CSV before re-run"
    return None


PAYMENT_METHOD_ACH = "ach"
PAYMENT_METHOD_CARD = "card"
PAYMENT_METHOD_PROVIDE_LATER = "provide_later"
PAYMENT_METHOD_CARD_NOT_UPDATED = "card_not_updated"
ACH_TRANSIT_DIGITS = 9
# 8.16.16: the ACH Savings skip was removed. card_not_updated / CARD_NOT_UPDATED_MESSAGE are kept only so
# older COMPLETE / Fixes files that still carry that error_type are recognised; nothing new produces them.
CARD_NOT_UPDATED_ERROR_TYPE = "card_not_updated"
INVALID_ACH_ERROR_TYPE = "invalid_ach"
MONTHLY_PAYMENT_EXCEEDS_LIMIT_ERROR_TYPE = "monthly_payment_exceeds_limit"
# Private value (a cap limited price); production reads the real number from private config. 0 in this public copy fails closed: 
# every estimate counts as over the cap, so no contract is quoted.
MONTHLY_PAYMENT_CAP = 0.0
CARD_NOT_UPDATED_MESSAGE = "ACH Savings is not accepted by PrivateCompany2 — card not updated"


def _blankish(raw) -> bool:
    text = str(raw or "").strip()
    return not text or text.lower() in ("nan", "none", "null", "nat")


def row_ach_transit_digits(row: dict) -> str:
    raw = _row_get_ci(row, "Transit #", "Transit", "TransitNum", "transit")
    return _only_digits(_strip_excel_number(raw))


def row_ach_account_digits(row: dict) -> str:
    raw = _row_get_ci(row, "Account #", "Account", "account")
    return _only_digits(_strip_excel_number(raw))


def row_has_ach_fields(row: dict) -> bool:
    """True when Transit # and Account # both have digits (ACH present)."""
    return bool(row_ach_transit_digits(row) and row_ach_account_digits(row))


ACH_ACCOUNT_TYPE_CHECKING = "checking"
ACH_ACCOUNT_TYPE_SAVINGS = "savings"
# 8.16.16 (Owner 10/20): savings accounts are entered on PrivateCompany2 as Checking; this note marks those rows.
ACH_SAVINGS_AS_CHECKING_NOTE = "ACH Savings entered as Checking"


def ach_account_type_word(text) -> str:
    """'checking' / 'savings' when the text clearly names one account type, else ''."""
    low = str(text or "").strip().lower()
    if not low:
        return ""
    has_savings = "saving" in low
    has_checking = "checking" in low or "chequing" in low
    if has_savings and not has_checking:
        return ACH_ACCOUNT_TYPE_SAVINGS
    if has_checking and not has_savings:
        return ACH_ACCOUNT_TYPE_CHECKING
    return ""


def ach_account_type_from_row(row: dict) -> str:
    """What account type the row says (8.16.16, replaces the QoL-N45 skip). Used to tag savings rows;
    PrivateCompany2 is always given Checking (Owner 10/20), and a PrivateCompany2 rejection is recorded and the run moves on.

    ACH Source Type (the account's own Source Type from PrivateCompany1, e.g. "ACH Savings") wins. Only when it
    is blank or does not name checking/savings do we read Payment Type (e.g. "ACH Savings"). Nothing
    named = checking, which is what PrivateCompany2 defaults to and what the bot always selected before.
    """
    for value in (
        _row_get_ci(row, "ACH Source Type", "ACH Source", "ACH Account Type"),
        _row_get_ci(row, "Payment Type"),
    ):
        kind = ach_account_type_word(value)
        if kind:
            return kind
    return ACH_ACCOUNT_TYPE_CHECKING


def ach_source_is_savings(row: dict) -> bool:
    """True when the account type the row says is savings (informational only; never skips)."""
    return ach_account_type_from_row(row) == ACH_ACCOUNT_TYPE_SAVINGS


def ach_source_is_checking(row: dict) -> bool:
    return ach_account_type_from_row(row) == ACH_ACCOUNT_TYPE_CHECKING


def select_ach_account_type_option(select_el, want: str, select_cls=None) -> str:
    """Pick PrivateCompany2's ACH account-type <option> for want ('checking'/'savings') and verify it stuck.

    Matches on option value or visible text, so 'savings', 'Savings' or 'Savings Account' all work.
    Returns the account type that is actually selected afterwards ('checking'/'savings'/'').
    Raises ValueError when the dropdown has no option for that type.
    """
    if select_cls is None:
        from selenium.webdriver.support.ui import Select as select_cls
    want = want if want in (ACH_ACCOUNT_TYPE_CHECKING, ACH_ACCOUNT_TYPE_SAVINGS) else ACH_ACCOUNT_TYPE_CHECKING
    sel = select_cls(select_el)
    seen: list[str] = []
    target_value = None
    target_text = None
    for opt in sel.options:
        value = str(opt.get_attribute("value") or "")
        text = str(getattr(opt, "text", "") or "")
        seen.append(text.strip() or value)
        if ach_account_type_word(value) == want or ach_account_type_word(text) == want:
            target_value, target_text = value, text
            break
    if target_value is None and target_text is None:
        raise ValueError(f"PrivateCompany2 account type dropdown has no {want} option (options: {', '.join(seen) or 'none'})")
    if target_value:
        sel.select_by_value(target_value)
    else:
        sel.select_by_visible_text(target_text)
    chosen = sel.first_selected_option
    return ach_account_type_word(chosen.get_attribute("value")) or ach_account_type_word(
        getattr(chosen, "text", "")
    )


def row_has_card_digits(row: dict) -> bool:
    """True when Card Number has a usable PAN (digits that are not all zeros)."""
    digits = _only_digits(str(row.get("Card Number", "") or ""))
    if not digits:
        return False
    if set(digits) == {"0"}:
        return False
    return True


def row_payment_type(row: dict) -> str:
    """Normalized Payment Type: ACH, CC, or blank."""
    raw = _row_get_ci(row, "Payment Type").strip().upper()
    if "SAVINGS" in raw:
        return "ACH"
    if raw in ("ACH", "BANK", "BANK TRANSFER", "CHECKING"):
        return "ACH"
    if raw in ("CC", "CARD", "CREDIT", "CREDIT CARD", "PAYMENT CARD"):
        return "CC"
    return raw


def resolve_conversion_payment_method(row: dict) -> str:
    """Payment Type (card or bank) chooses the PrivateCompany2 radio. ACH Savings is ACH like any other (8.16.16)."""
    ptype = row_payment_type(row)
    if ptype == "ACH" or (not ptype and row_has_ach_fields(row)):
        return PAYMENT_METHOD_ACH
    if ptype == "CC" or row_has_card_digits(row):
        if ptype == "CC" and not row_has_card_digits(row):
            return PAYMENT_METHOD_PROVIDE_LATER
        return PAYMENT_METHOD_CARD
    return PAYMENT_METHOD_PROVIDE_LATER


_PAYMENT_SCHEDULE_PROTECTION_KEYS = (
    "Protection",
    "Protections",
    "Protection Name",
    "Plan Name",
    "Warranty Plan",
)

PAYMENT_SCHEDULE_MISMATCH_ERROR_TYPE = "payment_schedule_mismatch"


def is_autoplan_1_row(row: dict) -> bool:
    """Autoplan 1 / Autoplan 6 Standard finance on 35 mo, not 48 (FS-B28)."""
    prot = str(_row_get_ci(row, *_PAYMENT_SCHEDULE_PROTECTION_KEYS) or "").strip()
    if not prot:
        return False
    low = prot.lower()
    if "autoplan 6" in low and "standard" in low:
        return True
    if "autoplan 1" in low:
        return True
    try:
        from store3_term_options import protection_to_pc2_pcoa_label

        mapped = (protection_to_pc2_pcoa_label().get(prot) or "").strip().lower()
        if mapped.startswith("autoplan 1"):
            return True
    except ImportError:
        pass
    return False


def expected_payment_schedule_finance_months(row: dict) -> int:
    """PrivateCompany2 `#quote_term` finance months expected before schedule Submit (FS-B28)."""
    if is_autoplan_1_row(row):
        return 35
    csv_term = _parse_term_months(row)
    if csv_term in (35, 36):
        return 35
    if csv_term == 60:
        return 48
    if csv_term == 48:
        return 48
    if csv_term > 0:
        return csv_term
    return 35


def expected_quote_term_value(row: dict) -> str:
    return str(expected_payment_schedule_finance_months(row))


def finance_months_for_monthly_cap(term_raw, row: dict | None = None) -> int:
    """Map CSV Term to finance months for Cost÷term estimate (36→35, 60→48; plan-aware when row given)."""
    if row is not None:
        return expected_payment_schedule_finance_months(row)
    m = re.search(r"\d+", str(term_raw or "").strip())
    csv_term = int(m.group(0)) if m else 36
    if csv_term == 36:
        return 35
    if csv_term == 60:
        return 48
    return csv_term


def parse_cost_amount(row: dict) -> float | None:
    raw = _row_get_ci(row, "Cost", "cost")
    if _blankish(raw):
        return None
    cleaned = re.sub(r"[^\d.]", "", str(raw))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


# Florida documentary stamp (Store3 / finance worksheet — QoL-N31)
_FL_STAMP_MULT = 1.0035
_FL_STAMP_DIVISOR = 100.351225
# Private value (a fee); production reads the real number from private config. 0 here only zeroes this estimate.
_FL_STAMP_UNIT_FEE = 0.0


def _parse_term_months(row: dict) -> int:
    raw = _row_get_ci(row, "Term", "term", "PolicyTerm", "TermsInstallments")
    m = re.search(r"\d+", str(raw or "").strip())
    return int(m.group(0)) if m else 0


def _parse_monthly_installment(row: dict) -> float | None:
    raw = _row_get_ci(
        row,
        "TermsInstallmentAmount",
        "Installment Amount",
        "Monthly Payment",
        "FinancePaymentAmount",
    )
    if _blankish(raw):
        return None
    cleaned = re.sub(r"[^\d.]", "", str(raw))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def is_florida_row(row: dict) -> bool:
    st = (_row_get_ci(row, "State", "CustomerState") or "").strip().upper()
    return st == "FL" or st == "FLORIDA"


def fl_stamp_units(base_total: float) -> int:
    """Step 2: ROUNDUP((T × 1.0035) / 100.351225, 0)."""
    if base_total <= 0:
        return 0
    return int(math.ceil((base_total * _FL_STAMP_MULT) / _FL_STAMP_DIVISOR))  # ROUNDUP


def fl_stamp_fee(base_total: float) -> float:
    """Step 3: N × fee."""
    return round(fl_stamp_units(base_total) * _FL_STAMP_UNIT_FEE, 2)


def fl_net_after_stamp(gross_cost: float) -> float:
    """Financed amount after stamp when PrivateCompany2 applies stamp to typed Cost."""
    return round(gross_cost - fl_stamp_fee(gross_cost), 2)


def fl_gross_cost_for_net_financed(net_financed: float) -> float:
    """Gross Cost to enter when PrivateCompany2 computes net = gross − stamp(gross)."""
    if net_financed <= 0:
        return 0.0
    gross = round(net_financed, 2)
    for _ in range(2000):
        if fl_net_after_stamp(gross) + 0.004 >= net_financed:
            return gross
        gross = round(gross + 0.01, 2)
    return gross


def fl_privatecompany2_home_financed(cost: float) -> float:
    """PrivateCompany2 FL Home amount financed = typed Cost + documentary stamps on that Cost."""
    return round(cost + fl_stamp_fee(cost), 2)


def fl_privatecompany2_home_cost_for_monthly(monthly: float, term: int) -> float:
    """Smallest Cost whose PrivateCompany2 amount financed ÷ finance months reaches the target monthly."""
    if monthly <= 0 or term <= 0:
        return 0.0
    months = finance_months_for_monthly_cap(term)
    if months <= 0:
        return 0.0
    target = round(monthly * months, 2)
    cost = round(target - fl_stamp_fee(target), 2)
    for _ in range(200):
        if fl_privatecompany2_home_financed(cost) + 0.004 >= target:
            break
        cost = round(cost + 0.01, 2)
    while cost > 0.01 and fl_privatecompany2_home_financed(round(cost - 0.01, 2)) + 0.004 >= target:
        cost = round(cost - 0.01, 2)
    return cost


def _policy_type_key(row: dict) -> str:
    return (_row_get_ci(row, "Policy Type", "PlanType") or "").strip().lower()


def privatecompany2_gross_cost_months(term: int, policy_type: str) -> int:
    """Months for payment×months → PrivateCompany2 Cost (Home CSV Term 36 → finance 35)."""
    if "home" in (policy_type or "").lower():
        return finance_months_for_monthly_cap(term)
    return term if term > 0 else 0


def fl_adjusted_financed_cost(
    monthly: float, term: int, *, policy_type: str = "auto"
) -> float:
    """FL Cost for PrivateCompany2. Auto: stamp on payment×term. Home: payment×finance months (no ×36 stamp)."""
    if monthly <= 0 or term <= 0:
        return 0.0
    months = privatecompany2_gross_cost_months(term, policy_type)
    if months <= 0:
        return 0.0
    if "home" in (policy_type or "").lower():
        return fl_privatecompany2_home_cost_for_monthly(monthly, term)
    base_total = round(monthly * months, 2)
    return round(base_total - fl_stamp_fee(base_total), 2)


def _aio_financed_monthly(cost: float, term: int) -> float | None:
    """Store3 AIO PayPlanAmountFinanced ≈ payment × (term − 1)."""
    if term <= 1 or cost <= 0:
        return None
    monthly = round(cost / (term - 1), 2)
    if abs(monthly * (term - 1) - cost) < 0.03:
        return monthly
    return None


def _fl_home_cost_already_privatecompany2_typed(
    current: float, term: int, *, monthly_from_csv: float | None = None
) -> bool:
    """True when Cost is already the inverse-stamp value for target payment (not AIO PayPlan)."""
    months = finance_months_for_monthly_cap(term)
    if months <= 0 or current <= 0:
        return False
    implied_mo = fl_privatecompany2_home_financed(current) / months
    want = fl_privatecompany2_home_cost_for_monthly(implied_mo, term)
    if abs(current - want) >= 0.02:
        return False
    if monthly_from_csv is not None and abs(implied_mo - monthly_from_csv) < 0.03:
        return True
    if implied_mo >= 49.0:
        return False
    aio_mo = _aio_financed_monthly(current, term)
    if aio_mo is None:
        return True
    return abs(aio_mo - implied_mo) > 0.12


def resolve_privatecompany2_cost_amount(row: dict) -> float | None:
    """Cost for PrivateCompany2 (QoL-N31): payment×finance months; FL Auto subtracts stamp fee."""
    term = _parse_term_months(row)
    monthly_from_csv = _parse_monthly_installment(row)
    monthly = monthly_from_csv
    current = parse_cost_amount(row)
    policy = _policy_type_key(row)
    months = privatecompany2_gross_cost_months(term, policy)

    if not is_florida_row(row) and monthly_from_csv is None:
        return current

    if (
        is_florida_row(row)
        and "home" in policy
        and current is not None
        and _fl_home_cost_already_privatecompany2_typed(
            current, term, monthly_from_csv=monthly_from_csv
        )
    ):
        return current

    if monthly is None and current is not None:
        monthly = _aio_financed_monthly(current, term)
        if (
            monthly is not None
            and is_florida_row(row)
            and "home" in policy
            and months > 0
            and abs(current - fl_gross_cost_for_net_financed(fl_net_after_stamp(current))) < 0.02
        ):
            payplan_mo = fl_net_after_stamp(current) / months
            if monthly > payplan_mo + 0.1:
                monthly = payplan_mo
        if monthly is None and months > 0:
            monthly = round(current / months, 2)

    if monthly is None or monthly <= 0:
        return current

    if months <= 0:
        return current

    resolved = fl_adjusted_financed_cost(monthly, term, policy_type=policy)
    if not is_florida_row(row):
        resolved = round(monthly * months, 2)

    if current is not None and abs(current - resolved) < 0.02:
        return current
    return resolved


def estimate_monthly_payment_from_csv(row: dict) -> tuple[float, float, int] | None:
    """Return (estimated_monthly, cost, finance_months) or None when Cost/Term unusable."""
    cost = parse_cost_amount(row)
    if cost is None:
        return None
    months = expected_payment_schedule_finance_months(row)
    if months <= 0:
        return None
    return cost / months, cost, months


def _parse_schedule_money(text: str | None) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r"[^\d.]", "", raw.replace(",", ""))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def validate_payment_schedule_csv_fields(row: dict) -> str | None:
    """Preflight: Term is on the frozen NC template. Monthly Payment is not required."""
    if _parse_term_months(row) <= 0:
        return "Term missing or invalid in CSV"
    return None


def validate_payment_schedule_readback(
    row: dict,
    *,
    term_seen: str | None,
    monthly_seen: str | None,
) -> str | None:
    """Compare PrivateCompany2 payment schedule to CSV Term (and Monthly Payment only if present)."""
    expected_term = expected_payment_schedule_finance_months(row)
    term_match = re.search(r"\d+", str(term_seen or ""))
    seen_term = int(term_match.group(0)) if term_match else None
    if seen_term != expected_term:
        plan_note = " (Autoplan 1 → 35 mo finance)" if is_autoplan_1_row(row) else ""
        return (
            f"Payment schedule term mismatch: PrivateCompany2 shows {seen_term} mo, "
            f"expected {expected_term} mo{plan_note}. "
            "Fix CSV Term or correct quote_term on schedule before converting."
        )
    csv_monthly = _parse_monthly_installment(row)
    if csv_monthly is None:
        return None
    seen_monthly = _parse_schedule_money(monthly_seen)
    if seen_monthly is None:
        return (
            "Could not read PrivateCompany2 monthly payment on schedule page "
            f"(quote_monthly_payment={monthly_seen!r})"
        )
    if abs(seen_monthly - csv_monthly) > 0.02:
        return (
            f"Payment schedule monthly mismatch: PrivateCompany2 ${seen_monthly:.2f} ≠ "
            f"CSV Monthly Payment ${csv_monthly:.2f} (finance term {expected_term} mo)"
        )
    return None


def parse_applied_schedule_term(text: str | None) -> int | None:
    """First integer in Loan Information Custom / slider text (FS-B33)."""
    m = re.search(r"\d+", str(text or ""))
    return int(m.group(0)) if m else None


def parse_applied_schedule_monthly(text: str | None) -> float | None:
    """Parse PrivateCompany2 applied monthly (slider or Loan Information Custom)."""
    return _parse_schedule_money(text)


def preferred_applied_schedule_term(*texts: str | None) -> str:
    for raw in texts:
        if parse_applied_schedule_term(raw) is not None:
            return str(raw or "").strip()
    return ""


def preferred_applied_schedule_monthly(*texts: str | None) -> str:
    for raw in texts:
        if parse_applied_schedule_monthly(raw) is not None:
            return str(raw or "").strip()
    return ""


APPLIED_PAYMENT_SCHEDULE_SCRAPE_JS = r"""
const text = (sel) => {
  const el = document.querySelector(sel);
  if (!el) return '';
  return (el.value || el.textContent || '').trim();
};
return {
  quote_term: text('#quote_term'),
  quote_term_hidden: text('input.field-value[name="quote[term]"]'),
  quote_term_slider: text('#quote_term_slider'),
  term_custom: text('.loan-information .amount.loan-term'),
  quote_monthly_payment: text('#quote_monthly_payment'),
  quote_monthly_slider: text('#quote_monthly_payment_slider'),
  monthly_custom: text('.loan-information .amount.monthly-payment')
};
"""


def parse_applied_schedule_from_html(html: str) -> dict[str, str]:
    """Parse applied term/monthly from an adjust-loan-form HTML snippet (tests/smokes)."""
    src = str(html or "")

    def _id_value(eid: str) -> str:
        pat_a = rf'id=["\']{re.escape(eid)}["\'][^>]*\bvalue=["\']([^"\']*)["\']'
        pat_b = rf'\bvalue=["\']([^"\']*)["\'][^>]*id=["\']{re.escape(eid)}["\']'
        m = re.search(pat_a, src, re.I) or re.search(pat_b, src, re.I)
        return (m.group(1) or "").strip() if m else ""

    def _css_amount(css_class: str) -> str:
        m = re.search(
            rf'class=["\'][^"\']*\bamount\b[^"\']*\b{re.escape(css_class)}\b[^"\']*["\'][^>]*>([^<]*)',
            src,
            re.I,
        )
        if m:
            return unescape(m.group(1)).strip()
        m = re.search(
            rf'class=["\'][^"\']*\b{re.escape(css_class)}\b[^"\']*\bamount\b[^"\']*["\'][^>]*>([^<]*)',
            src,
            re.I,
        )
        return unescape(m.group(1)).strip() if m else ""

    hidden_term = ""
    for tag in re.findall(r"<input\b[^>]*>", src, re.I):
        if "field-value" not in tag or "quote[term]" not in tag:
            continue
        vm = re.search(r'\bvalue=["\']([^"\']*)["\']', tag, re.I)
        if vm:
            hidden_term = (vm.group(1) or "").strip()
            break

    return {
        "quote_term": _id_value("quote_term"),
        "quote_term_slider": _id_value("quote_term_slider"),
        "quote_term_hidden": hidden_term,
        "term_custom": _css_amount("loan-term"),
        "quote_monthly_payment": _id_value("quote_monthly_payment"),
        "quote_monthly_slider": _id_value("quote_monthly_payment_slider"),
        "monthly_custom": _css_amount("monthly-payment"),
    }


def validate_applied_payment_schedule(
    row: dict,
    *,
    term_applied: str | None,
    monthly_applied: str | None,
) -> str | None:
    """Compare PrivateCompany2 applied (Custom/slider) term to the sheet (FS-B33). Monthly only if CSV has it."""
    expected_term = expected_payment_schedule_finance_months(row)
    seen_term = parse_applied_schedule_term(term_applied)
    if seen_term is None:
        return (
            "Could not read PrivateCompany2 applied loan term on schedule page "
            f"(applied={term_applied!r})"
        )
    if seen_term != expected_term:
        return (
            f"PrivateCompany2 recast loan term: applied {seen_term} mo, sheet expects {expected_term} mo. "
            "Do not convert — mileage/coverage changed the finance term. "
            "Fix plan or miles with sales; do NOT re-run until corrected."
        )
    csv_monthly = _parse_monthly_installment(row)
    if csv_monthly is None:
        return None
    seen_monthly = parse_applied_schedule_monthly(monthly_applied)
    if seen_monthly is None:
        return (
            "Could not read PrivateCompany2 applied monthly payment on schedule page "
            f"(applied={monthly_applied!r})"
        )
    if abs(seen_monthly - csv_monthly) > 0.02:
        return (
            f"PrivateCompany2 recast monthly payment: applied ${seen_monthly:.2f} ≠ "
            f"sheet ${csv_monthly:.2f} (finance term {expected_term} mo). "
            "Do not convert — mileage/coverage changed the payment. "
            "Fix plan or miles with sales; do NOT re-run until corrected."
        )
    return None


def protection_family_key(name: str | None) -> str:
    """Normalize PrivateCompany2 protection labels so Autoplan 3 ≠ Autoplan 5 (FS-B33)."""
    low = str(name or "").strip().lower()
    if not low:
        return ""
    if "autoplan 5 +" in low or "autoplan 5 plus" in low:
        return "critical_plus"
    if "autoplan 5" in low:
        return "critical"
    if "autoplan 3" in low or "autoplan3" in low or "exclusionary" in low:
        return "autoplan3"
    if "autoplan 4" in low or "stated" in low:
        return "autoplan 4"
    if "autoplan 2" in low or re.search(r"\bept\b", low) or re.search(r"\bep\b", low):
        return "ept"
    if "autoplan 6" in low or "autoplan 1" in low:
        return "standard"
    if "homeplan 1" in low:
        return "home_homeplan_1"
    if "homeplan 2" in low:
        return "home_homeplan_2"
    if "homeplan 3" in low:
        return "home_homeplan_3"
    if "homeplan 4" in low:
        return "home_homeplan_4"
    if "electronics" in low or "consumer electronics" in low:
        return "home_electronics"
    return re.sub(r"[^a-z0-9]+", "", low)


def pick_matching_protection_label(csv_protection: str, option_texts: list[str]) -> str | None:
    """Pick the dropdown option in the same plan family as the sheet. No cross-plan fallback."""
    wanted = str(csv_protection or "").strip()
    options = [str(o or "").strip() for o in option_texts if str(o or "").strip()]
    if not wanted or not options:
        return None
    if wanted in options:
        return wanted
    want_fam = protection_family_key(wanted)
    if not want_fam:
        return None
    for opt in options:
        if protection_family_key(opt) == want_fam:
            return opt
    return None


def protection_selection_matches_csv(csv_protection: str, picked: str | None) -> bool:
    if not str(csv_protection or "").strip() or not str(picked or "").strip():
        return False
    return protection_family_key(csv_protection) == protection_family_key(picked)


def format_plan_unavailable_message(csv_protection: str, picked: str | None, options: list[str]) -> str:
    shown = ", ".join(repr(o) for o in options[:8]) or "(none)"
    got = repr(picked) if picked else "(none)"
    return (
        f"PrivateCompany2 did not offer sheet protection {csv_protection!r} (selected {got}; "
        f"options: {shown}). Mileage/coverage likely hid the plan. "
        "Do not convert; fix plan or miles with sales; do NOT re-run until corrected."
    )


def csv_auto_mileage_int(row: dict) -> int | None:
    raw = _only_digits(_row_get_ci(row, "Mileage", "mileage"))
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def csv_protection_label(row: dict) -> str:
    return str(_row_get_ci(row, *_PAYMENT_SCHEDULE_PROTECTION_KEYS) or "").strip()


def auto_mileage_limit_for_row(row: dict) -> tuple[int, bool, str]:
    """Return (cap, fail_at_or_above, kind) for FS-B27.

    Autoplan 4 / Autoplan 3: skip at 165,000+.
    Autoplan 2 / Autoplan 1: skip at 240,000+.
    Critical / Autoplan 5 +: convert past 250,000 if under 275,000.
    Other Auto: skip when Mileage exceeds 250,000.
    """
    fam = protection_family_key(csv_protection_label(row))
    if fam in MILEAGE_CAP_CRITICAL_FAMILIES:
        return PRIVATECOMPANY2_CRITICAL_MILEAGE_MAX, True, "critical"
    if fam in MILEAGE_CAP_165K_FAMILIES:
        return PRIVATECOMPANY2_AUTOPLAN_4_AUTOPLAN3_MILEAGE_MAX, True, "165k"
    if fam in MILEAGE_CAP_240K_FAMILIES:
        return PRIVATECOMPANY2_STANDARD_FAMILY_MILEAGE_MAX, True, "240k"
    return PRIVATECOMPANY2_AUTO_MILEAGE_MAX, False, "default"


def format_mileage_over_privatecompany2_message(
    miles: int,
    cap: int | None = None,
    *,
    kind: str = "default",
) -> str:
    limit = PRIVATECOMPANY2_AUTO_MILEAGE_MAX if cap is None else cap
    if kind == "165k":
        return (
            f"CSV Mileage {miles:,} is at or over the {limit:,} cap for this plan "
            "(Autoplan 4 and Autoplan 3 skip at 165,000+). "
            "Fix mileage or plan with sales; do NOT re-run until corrected."
        )
    if kind == "240k":
        return (
            f"CSV Mileage {miles:,} is at or over the {limit:,} cap for this plan "
            "(Autoplan 2 and Autoplan 1 skip at 240,000+). "
            "Fix mileage or plan with sales; do NOT re-run until corrected."
        )
    if kind == "critical":
        return (
            f"CSV Mileage {miles:,} is not under Autoplan 5 cap ({limit:,}) — "
            "Critical / Autoplan 5 + may convert past 250,000 but must be under 275,000. "
            "Fix mileage or plan with sales; do NOT re-run until corrected."
        )
    return (
        f"CSV Mileage {miles:,} exceeds PrivateCompany2 Auto cap ({limit:,}) — "
        "protections/plan will not clear. Fix mileage or plan with sales; do NOT re-run until corrected."
    )


def validate_auto_mileage_privatecompany2_cap(row: dict) -> str | None:
    """FS-B27: block Auto rows over the plan mileage cap before quote."""
    miles = csv_auto_mileage_int(row)
    if miles is None:
        return None
    cap, fail_at_or_above, kind = auto_mileage_limit_for_row(row)
    over = miles >= cap if fail_at_or_above else miles > cap
    if not over:
        return None
    return format_mileage_over_privatecompany2_message(miles, cap, kind=kind)


def preflight_error_type(message: str) -> str:
    """Map validate_mixed_row text to COMPLETE error_type for Fixes / Re-run."""
    text = str(message or "")
    low = text.lower()
    if any(token in text for token in ("165,000", "240,000", "250,000", "275,000")) or (
        "mileage" in low and ("exceeds" in low or "cap" in low or "at or over" in low)
    ):
        return MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE
    if CARD_NOT_UPDATED_MESSAGE.lower() in low or "card not updated" in low:
        return CARD_NOT_UPDATED_ERROR_TYPE
    if "transit #" in low or "account #" in low or "invalid transit" in low:
        return INVALID_ACH_ERROR_TYPE
    if "card number" in low:
        return "invalid_card_number"
    if "policy type" in low or "blank required" in low:
        return CSV_PREFLIGHT_ERROR_TYPE
    return CSV_PREFLIGHT_ERROR_TYPE


def validate_monthly_payment_cap(row: dict) -> str | None:
    """FS-B24: Fail before quote when Cost÷finance months exceeds MONTHLY_PAYMENT_CAP."""
    est = estimate_monthly_payment_from_csv(row)
    if est is None:
        return None
    monthly, cost, months = est
    if monthly > MONTHLY_PAYMENT_CAP:
        return (
            f"Estimated monthly ${monthly:.2f} exceeds ${MONTHLY_PAYMENT_CAP:.0f} cap "
            f"(Cost {cost:.2f} / {months} mo)"
        )
    return None


def validate_ach_csv(row: dict) -> str | None:
    """FS-B17: Transit must be exactly 9 digits; Account must be numeric. None if OK."""
    transit_raw = _row_get_ci(row, "Transit #", "Transit", "TransitNum", "transit")
    account_raw = _row_get_ci(row, "Account #", "Account", "account")
    for label, raw in (("Transit #", transit_raw), ("Account #", account_raw)):
        excel_err = validate_payment_field_not_excel_corrupted(label, raw)
        if excel_err:
            return excel_err
    transit = _only_digits(_strip_excel_number(transit_raw))
    account = _only_digits(_strip_excel_number(account_raw))
    if set(transit) == {"0"}:
        return f"Transit # is all zeros ('{transit_raw}') — fix CSV before re-run"
    if len(transit) != ACH_TRANSIT_DIGITS:
        return (
            f"Invalid Transit # — need exactly {ACH_TRANSIT_DIGITS} digits "
            f"(got {len(transit)} from '{transit_raw}')"
        )
    if _blankish(account_raw) or not account:
        return "Account # is missing"
    if set(account) == {"0"}:
        return f"Account # is all zeros ('{account_raw}') — fix CSV before re-run"
    return None


def ach_bank_name_from_row(row: dict) -> str:
    name = _row_get_ci(row, "Bank", "Bank Name").strip()
    return name or "Bank"


def _load_input_by_quote_id(input_path: Path | None) -> dict[str, dict]:
    if input_path is None or not input_path.is_file():
        return {}
    index: dict[str, dict] = {}
    with open(input_path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            qid = _row_get_ci(row, "Quote ID", "QuoteId", "quote_id")
            if qid:
                index[qid] = dict(row)
    return index


def resolve_master_sales_log_path(explicit: Path | str | None = None) -> Path | None:
    """Optional Master Sales Log for QuoteId → AssignedTo lookup (QoL-N22)."""
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return path
    try:
        from configparser import ConfigParser

        from privatecompany2_combined_conversion import find_config_path

        cfg_path = find_config_path()
        if not cfg_path:
            return None
        cfg = ConfigParser()
        cfg.read(cfg_path)
        if cfg.has_section("SALES") and cfg.has_option("SALES", "master_sales_log_path"):
            path = Path(cfg.get("SALES", "master_sales_log_path").strip())
            if path.is_file():
                return path
    except Exception:
        pass
    return None


def _load_master_sales_index(path: Path | None) -> dict[str, dict]:
    index: dict[str, dict] = {}
    if path is None or not path.is_file():
        return index
    try:
        with open(path, newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                qid = _row_get_ci(row, "QuoteId", "Quote ID", "quote_id")
                if qid and qid not in index:
                    index[qid] = dict(row)
    except OSError:
        pass
    return index


def _agent_quality_ledger_path() -> Path:
    return Path(__file__).resolve().parent / "runs" / AGENT_QUALITY_LEDGER_NAME


def _has_weird_name_chars(name: str) -> bool:
    text = str(name or "")
    if text != text.strip() or "  " in text:
        return True
    return any(ord(ch) < 32 for ch in text)


def collect_data_quality_issues(
    input_row: dict | None,
    complete_row: dict,
    *,
    sales_row: dict | None = None,
) -> list[dict]:
    """Return issue dicts (issue_category, issue_detail, auto_corrected) for Agent Report."""
    from privatecompany2_combined_conversion import (
        _is_postal_code_pushback,
        normalize_customer_first_name,
        normalize_us_zip,
    )

    issues: list[dict] = []
    input_row = input_row or {}
    sales_row = sales_row or {}
    status = str(complete_row.get("status") or "").strip()
    error_type = str(complete_row.get("error_type") or "").strip()
    error_message = str(complete_row.get("error_message") or "").strip()
    notes = str(complete_row.get("notes") or "").strip()

    def _add(category: str, detail: str, auto_corrected: str = "no") -> None:
        detail = str(detail or "").strip()
        if not detail:
            return
        issues.append(
            {
                "issue_category": category,
                "issue_detail": detail,
                "auto_corrected": auto_corrected,
            }
        )

    raw_first = _row_get_ci(input_row, "Customer First Name", "First Name")
    if raw_first:
        fixed_first = normalize_customer_first_name(raw_first)
        if fixed_first != raw_first.strip():
            _add(
                "name",
                f"First name '{raw_first.strip()}' → '{fixed_first}' (& suffix or extra tokens)",
                "yes",
            )
        if _has_weird_name_chars(raw_first):
            _add("name", f"First name has extra spaces or odd characters: '{raw_first}'")

    raw_last = _row_get_ci(input_row, "Customer Last Name", "Last Name")
    if raw_last and _has_weird_name_chars(raw_last):
        _add("name", f"Last name has extra spaces or odd characters: '{raw_last}'")

    raw_zip = _row_get_ci(input_row, "Customer Zip Code", "Zip")
    if raw_zip:
        fixed_zip = normalize_us_zip(raw_zip)
        if fixed_zip and fixed_zip != raw_zip.strip():
            _add("zip", f"Zip '{raw_zip.strip()}' → padded '{fixed_zip}'", "yes")
        sales_zip = _only_digits(_row_get_ci(sales_row, "BillingPostalCode"))[:5]
        input_zip = _only_digits(raw_zip)[:5]
        if sales_zip and input_zip and sales_zip != input_zip:
            _add(
                "zip",
                f"Input zip {input_zip} differs from sales log BillingPostalCode {sales_zip}",
            )

    input_email = _row_get_ci(input_row, "Email")
    if input_email and "@gmai.com" in input_email.lower():
        _add("email", "Email typo @gmai.com (bot can correct to @gmail.com)", "yes")
    if error_type == "email_invalid":
        _add("email", error_message or "PrivateCompany2 rejected CSV email")
    if error_type == EMAIL_FALLBACK_ERROR_TYPE:
        _add(
            "email",
            error_message or "CSV email rejected; bot used phone fallback",
            "partial",
        )
    if input_email and sales_row:
        sales_email = _row_get_ci(sales_row, "Email").lower()
        if sales_email and input_email.lower() != sales_email:
            _add(
                "email",
                f"Input email '{input_email}' differs from sales log '{sales_email}'",
            )

    city = _row_get_ci(input_row, "City")
    if not city:
        _add("city", "City blank in input CSV")
    if error_type in CITY_ERROR_TYPES:
        _add("city", error_message or "PrivateCompany2 left City blank for this zip")
    if error_type == "step1_field_error":
        if "city" in error_message.lower():
            _add("city", error_message)
        elif _is_postal_code_pushback(error_message):
            _add("city", error_message or "Postal code / county mismatch for address")
    for part in notes.split(";"):
        part = part.strip()
        if part.lower().startswith("region retry:"):
            _add("city", part, "yes")

    if error_type == "VIN already exists":
        _add("vin", error_message or "VIN already exists in PrivateCompany2")
    if error_type in (WRONG_VIN_ERROR_TYPE, "vehicle_details_failed"):
        _add("vin", error_message or "WRONG VIN")

    if error_type in PAYMENT_ISSUE_ERROR_TYPES:
        _add("payment", error_message or error_type)
    if error_type in PROTECTIONS_ISSUE_ERROR_TYPES:
        _add("protections", error_message or error_type)

    if status == "SUCCESS" and error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
        _add(
            "converted_alert",
            error_message or "Payment OK but loan ID not captured",
        )
    elif status == "SUCCESS" and notes:
        note_lower = notes.lower()
        if "auto-fix retry" in note_lower or "qol-n23" in note_lower:
            _add("converted_alert", notes, "yes")
        elif any(
            token in note_lower
            for token in (
                "producer code",
                "email",
                "fallback",
                "loan",
                "region retry",
                "loan_id",
            )
        ):
            _add("converted_alert", notes, "partial")

    if status in _FAIL_STATUSES and error_type:
        covered = {i["issue_category"] for i in issues}
        if error_type == EMAIL_FALLBACK_ERROR_TYPE:
            pass
        elif error_type in PAYMENT_ISSUE_ERROR_TYPES and "payment" not in covered:
            _add("payment", error_message or error_type)
        elif error_type in PROTECTIONS_ISSUE_ERROR_TYPES and "protections" not in covered:
            _add("protections", error_message or error_type)
        elif error_type in ("VIN already exists", WRONG_VIN_ERROR_TYPE, "vehicle_details_failed"):
            pass
        elif error_type in CITY_ERROR_TYPES or (
            error_type == "step1_field_error"
            and ("city" in error_message.lower() or _is_postal_code_pushback(error_message))
        ):
            pass
        elif error_type == "email_invalid":
            pass
        elif not covered:
            _add("other", f"{error_type}: {error_message}".strip(": "))

    seen: set[tuple[str, str]] = set()
    deduped: list[dict] = []
    for item in issues:
        key = (item["issue_category"], item["issue_detail"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    note_lower = notes.lower()
    if status == "SUCCESS" and ("auto-fix retry" in note_lower or "qol-n23" in note_lower):
        for item in deduped:
            if item["issue_category"] in ("name", "zip", "email", "city"):
                if str(item.get("auto_corrected") or "no").lower() not in ("yes",):
                    item["auto_corrected"] = "yes"
    return deduped


def build_agent_report_rows(
    complete_rows: list[dict],
    input_index: dict[str, dict],
    sales_index: dict[str, dict],
    *,
    run_date: str,
    batch_file: str,
) -> list[dict]:
    rows: list[dict] = []
    for complete_row in complete_rows:
        qid = str(complete_row.get("quote_id") or "").strip()
        if not qid:
            continue
        input_row = input_index.get(qid)
        sales_row = sales_index.get(qid)
        fixes_meta = _fixes_row(complete_row)
        issues = collect_data_quality_issues(
            input_row, complete_row, sales_row=sales_row
        )
        if not issues:
            continue
        customer_name = str(complete_row.get("name") or "").strip()
        for issue in issues:
            rows.append(
                {
                    "run_date": run_date,
                    "batch_file": batch_file,
                    "quote_id": qid,
                    "customer_name": customer_name,
                    "status": str(complete_row.get("status") or "").strip(),
                    "issue_category": issue["issue_category"],
                    "issue_detail": issue["issue_detail"],
                    "sales_agent": _row_get_ci(sales_row, "AssignedTo"),
                    "sales_manager": _row_get_ci(sales_row, "SalesRepManager"),
                    "sales_email": _row_get_ci(sales_row, "Email"),
                    "error_type": str(complete_row.get("error_type") or "").strip(),
                    "error_message": str(complete_row.get("error_message") or "").strip(),
                    "notes": str(complete_row.get("notes") or "").strip(),
                    "fix_action": fixes_meta.get("fix_action", ""),
                    "rerun_eligible": fixes_meta.get("rerun_eligible", ""),
                    "auto_corrected": issue.get("auto_corrected", "no"),
                }
            )
    return rows


def _append_agent_quality_ledger(rows: list[dict]) -> Path | None:
    if not rows:
        return None
    ledger_path = _agent_quality_ledger_path()
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not ledger_path.is_file() or ledger_path.stat().st_size == 0

    def _write() -> None:
        with open(ledger_path, "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=AGENT_REPORT_FIELDNAMES)
            if write_header:
                writer.writeheader()
            for row in rows:
                writer.writerow({k: row.get(k, "") for k in AGENT_REPORT_FIELDNAMES})

    if write_with_retry is not None:
        write_with_retry(_write)
    else:
        _write()
    return ledger_path


def _write_agent_quality_csv(rows: list[dict], dest: Path) -> Path | None:
    if not rows:
        return None

    def _write() -> None:
        with open_excel_csv_for_write(dest) as handle:
            writer = csv.DictWriter(handle, fieldnames=AGENT_REPORT_FIELDNAMES, lineterminator="\r\n")
            writer.writeheader()
            for row in rows:
                writer.writerow(excel_csv_row({k: row.get(k, "") for k in AGENT_REPORT_FIELDNAMES}))

    if write_with_retry is not None:
        write_with_retry(_write)
    else:
        _write()
    return dest


def _lookup_city_from_zip(zip_code: str) -> str:
    z = _only_digits(zip_code)[:5]
    if len(z) != 5:
        return ""
    try:
        import json
        from urllib.request import urlopen

        with urlopen(f"https://api.zippopotam.us/us/{z}", timeout=6) as resp:
            data = json.load(resp)
        places = data.get("places") or []
        if places:
            return str(places[0].get("place name") or "").strip()
    except Exception:
        pass
    return ""


def _input_row_to_template(input_row: dict) -> dict[str, str]:
    apt = _row_get_ci(
        input_row,
        "Apt/Suite/Unit",
        "Apt/Suit/Unit",
        "Apt/Suite/Unit",
    )
    out: dict[str, str] = {}
    for header in INPUT_TEMPLATE_HEADERS:
        if header == "Apt/Suite/Unit":
            out[header] = apt
            continue
        aliases = (header,)
        if header == "Policy Type":
            aliases = ("Policy Type", "Plan", "Plan Type")
        out[header] = _row_get_ci(input_row, *aliases)
    return out


def _apply_failure_corrections(
    row: dict[str, str],
    fail_row: dict,
    cc_index: dict[str, dict],
) -> tuple[dict[str, str], list[str]]:
    """Apply known fixes; return updated row and list of correction notes."""
    notes = _mutate_row_corrections(row, fail_row, cc_index)

    if fail_row.get("error_type") in ("protections_timeout", "TimeoutException"):
        notes.append("Re-run on v8.10.27+ (Term 35 Auto handled in bot)")

    if fail_row.get("error_type") in (
        "card_not_added",
        "payment_modal_failed",
        "payment_radio_failed",
        "payment_field_failed",
        "payment_finalize_failed",
        "payment_not_verified",
    ):
        notes.append(
            "Re-run with workers=1, headless off for Home payment UI; see payment_stage/primary_failure"
        )

    if (
        str(fail_row.get("error_type") or "").strip() == "protections_incomplete"
        or str(fail_row.get("primary_failure") or "").strip() == PROTECTION_INFORMATION_NEXT_PRIMARY
    ):
        notes.append(
            "Home: Protection Information #protection_options_next — re-run workers=1, headless off"
        )

    if str(fail_row.get("error_type") or "").strip() == "email_invalid" and not any(
        "CellPhone@example.net" in n for n in notes
    ):
        notes.append("Fix Email and ensure Cell Phone is populated")

    fix_action = str(fail_row.get("fix_action") or "").strip()
    if not fix_action:
        fix_action = resolve_fix_action(
            str(fail_row.get("error_type") or ""),
            str(fail_row.get("error_message") or ""),
        )
    if notes:
        fix_action = "; ".join(notes)
    return row, [fix_action]


def _build_rerun_input_row(
    fail_row: dict,
    cc_index: dict[str, dict],
    input_index: dict[str, dict],
) -> list[str]:
    qid = str(fail_row.get("quote_id") or "").strip()
    if qid in input_index:
        row = _input_row_to_template(input_index[qid])
    else:
        first, last = _split_customer_name(str(fail_row.get("name") or ""))
        row = {header: "" for header in INPUT_TEMPLATE_HEADERS}
        row["Quote ID"] = qid
        row["Customer First Name"] = first
        row["Customer Last Name"] = last
        row["Policy Type"] = (
            str(fail_row.get("policy_type") or "")[:1].upper()
            + str(fail_row.get("policy_type") or "")[1:].lower()
        )
        row["VIN"] = str(fail_row.get("vin") or "").strip()
        row["Email"] = str(fail_row.get("email_used") or "").strip()
        row["Policy Number"] = str(fail_row.get("policy_number") or "").strip()

    row, corrections = _apply_failure_corrections(row, fail_row, cc_index)
    fix_action = corrections[0] if corrections else resolve_fix_action(
        str(fail_row.get("error_type") or ""),
        str(fail_row.get("error_message") or ""),
    )
    return [row.get(header, "") for header in INPUT_TEMPLATE_HEADERS] + [fix_action]


def publish_fixes_workbook(
    input_path: Path,
    results_path: Path,
    *,
    auto_open: bool = True,
    dest_path: Path | None = None,
    cc_scrub_path: Path | None = None,
    input_csv_path: Path | None = None,
    include_rerun_input: bool = False,
    sales_log_path: Path | str | None = None,
) -> Path | None:
    """Write {input}_Fixes.xlsx with Re-run + Agent Report sheets (QoL-N22)."""
    try:
        rows = _read_result_rows(results_path)
    except OSError:
        return None

    if not rows:
        return None

    source_input = input_csv_path or input_path
    input_index = _load_input_by_quote_id(source_input)
    sales_index = _load_master_sales_index(
        resolve_master_sales_log_path(sales_log_path)
    )
    run_date = time.strftime("%Y-%m-%d %H:%M:%S")
    batch_file = input_path.name
    agent_rows = build_agent_report_rows(
        rows,
        input_index,
        sales_index,
        run_date=run_date,
        batch_file=batch_file,
    )
    rerun_failures = _rerun_failure_rows(rows)

    if not _should_publish_fixes_workbook(rows) and not agent_rows:
        return None

    dest = dest_path or input_path.with_name(f"{input_path.stem}_Fixes.xlsx")
    add_rerun_input = include_rerun_input and bool(rerun_failures)

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        return None

    wb = Workbook()
    cc_index = _load_cc_scrub_index(cc_scrub_path) if cc_scrub_path else {}

    if add_rerun_input:
        ws_rerun = wb.active
        ws_rerun.title = RERUN_SHEET_NAME
        headers = list(INPUT_TEMPLATE_HEADERS) + [RERUN_CORRECTION_HEADER]
        ws_rerun.append(headers)
        for cell in ws_rerun[1]:
            cell.font = Font(bold=True)
        highlight = PatternFill("solid", fgColor="FFF2CC")
        city_col = headers.index("City") + 1
        email_col = headers.index("Email") + 1
        vin_col = headers.index("VIN") + 1
        name_col = headers.index("Customer First Name") + 1
        for fail_row in rerun_failures:
            ws_rerun.append(_build_rerun_input_row(fail_row, cc_index, input_index))
            row_idx = ws_rerun.max_row
            et = str(fail_row.get("error_type") or "")
            em = str(fail_row.get("error_message") or "").lower()
            if (et in CITY_ERROR_TYPES or et == "step1_field_error") and "city" in em:
                ws_rerun.cell(row=row_idx, column=city_col).fill = highlight
            if et == "email_invalid" or et == EMAIL_FALLBACK_ERROR_TYPE:
                ws_rerun.cell(row=row_idx, column=email_col).fill = highlight
            corr = str(ws_rerun.cell(row=row_idx, column=len(headers)).value or "")
            if et in ("VIN already exists", WRONG_VIN_ERROR_TYPE, "vehicle_details_failed") or (
                "O→0" in corr or "I→1" in corr or "Q→0" in corr
            ):
                ws_rerun.cell(row=row_idx, column=vin_col).fill = highlight
            if "name" in em or "&" in str(ws_rerun.cell(row=row_idx, column=name_col).value or ""):
                ws_rerun.cell(row=row_idx, column=name_col).fill = highlight
        ws_rerun.freeze_panes = "A2"
        _autosize_sheet(ws_rerun, headers)

    if agent_rows:
        if add_rerun_input:
            ws_agent = wb.create_sheet(AGENT_REPORT_SHEET_NAME)
        else:
            ws_agent = wb.active
            ws_agent.title = AGENT_REPORT_SHEET_NAME
        ws_agent.append(list(AGENT_REPORT_FIELDNAMES))
        for cell in ws_agent[1]:
            cell.font = Font(bold=True)
        for row in agent_rows:
            ws_agent.append([row.get(col, "") for col in AGENT_REPORT_FIELDNAMES])
        ws_agent.freeze_panes = "A2"
        _autosize_sheet(ws_agent, list(AGENT_REPORT_FIELDNAMES))
    elif not add_rerun_input:
        return None

    if add_rerun_input or agent_rows:
        ws_rules = wb.create_sheet(RULES_SHEET_NAME)
        rerun_rules = list(RULES_SHEET_LINES) + [
            ("", "", "", ""),
            ("Re-run sheet", "", "", ""),
            (
                "Re-run tab",
                "Per row",
                "Merged from original input CSV + applied fixes (name/zip/city/email/card)",
            ),
            (
                "Correction Needed",
                "Last column",
                "What the bot changed or what still needs manual fix",
            ),
            (
                "Non-rerunnable",
                "Agent Report",
                "VIN exists / duplicate customer / converted email fallback — rerun_eligible=no",
            ),
            (
                "Agent Report",
                "All issues",
                "Quote ID + issue + sales agent (when Master Sales Log path configured)",
            ),
            (
                "Master Sales Log",
                "Optional",
                "[SALES] master_sales_log_path in config.txt — AssignedTo = sales_agent",
            ),
            (
                "Cumulative ledger",
                "Always",
                f"source/runs/{AGENT_QUALITY_LEDGER_NAME} appends every Agent Report row",
            ),
            (
                "Per-run CSV",
                "When issues",
                "{input}_AgentQuality.csv next to Fixes workbook",
            ),
            (
                "Bot rerun CSV",
                "Auto",
                "{input}_Rerun.csv (UTF-8 comma CSV, template columns) — prefer over Excel Save As",
            ),
        ]
        for line in rerun_rules:
            padded = list(line) + [""] * (4 - len(line))
            ws_rules.append(padded[:4])
        _style_rules_sheet(ws_rules, rerun_rules)
        ws_rules.freeze_panes = "A5"

    agent_csv = input_path.with_name(f"{input_path.stem}_AgentQuality.csv")
    _write_agent_quality_csv(agent_rows, agent_csv)
    _append_agent_quality_ledger(agent_rows)

    def _save() -> None:
        wb.save(dest)

    if write_with_retry is not None:
        write_with_retry(_save)
    else:
        _save()

    if add_rerun_input:
        publish_rerun_input_csv(
            input_path,
            rerun_failures,
            input_index=input_index,
            cc_index=cc_index,
            auto_open=auto_open,
        )

    if auto_open:
        try:
            os.startfile(dest)
        except OSError:
            pass
    return dest


def publish_complete_results(
    input_path: Path,
    results_path: Path,
    *,
    incomplete: bool = False,
    auto_open: bool = True,
) -> Path:
    stem = input_path.stem
    suffix = "_Incomplete" if incomplete else "_Complete"
    dest = input_path.with_name(f"{stem}{suffix}.csv")
    if dest.exists() and dest.resolve() != results_path.resolve():
        prior = dest.with_name(f"{dest.stem}_prior{dest.suffix}")
        dest.replace(prior)
    if results_path.resolve() != dest.resolve():
        if write_with_retry is not None:
            write_with_retry(lambda: shutil.copy2(results_path, dest))
        else:
            shutil.copy2(results_path, dest)
    # Rewrite QuoteId/LoanId without Excel text prefixes; ints for digit IDs.
    try:
        _rewrite_complete_ids_csv(dest)
    except Exception:
        pass
    try:
        write_complete_xlsx_from_csv(dest)
    except Exception:
        pass
    if auto_open and not incomplete:
        try:
            os.startfile(dest)
        except OSError:
            pass
    return dest


def _rewrite_complete_ids_csv(results_path: Path) -> None:
    """Normalize quote_id/loan_id on an existing Complete/Incomplete CSV in place."""
    rows = _read_result_rows(results_path)
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    changed = False
    out_rows = []
    for row in rows:
        new_row = dict(row)
        for key in ("quote_id", "loan_id"):
            if key not in new_row:
                continue
            coerced = coerce_complete_id_for_export(new_row.get(key))
            # csv stores values as strings when read back; compare normalized forms
            if normalize_complete_id_value(new_row.get(key)) != normalize_complete_id_value(coerced) or (
                str(new_row.get(key) or "").startswith("'")
            ):
                changed = True
            new_row[key] = coerced
        out_rows.append(new_row)
    # Always rewrite so DictWriter emits unquoted ints for digit IDs.
    changed = True
    if not changed:
        return

    def _write() -> None:
        with open_excel_csv_for_write(results_path) as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore", lineterminator="\r\n")
            writer.writeheader()
            for row in out_rows:
                writer.writerow(excel_csv_row({k: row.get(k, "") for k in fieldnames}))

    if write_with_retry is not None:
        write_with_retry(_write)
    else:
        _write()


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class EtaTracker:
    def __init__(self, total: int, workers: int, *, min_samples: int = 5, alpha: float = 0.25):
        self.total = max(int(total), 0)
        self.workers = max(int(workers), 1)
        self.min_samples = min_samples
        self.alpha = alpha
        self.completed = 0
        self.avg_job_sec: float | None = None
        self.started_at = time.monotonic()
        self.last_job_at = self.started_at

    def set_workers(self, workers: int) -> None:
        self.workers = max(int(workers), 1)

    def on_job_done(self, elapsed_sec: float | None = None) -> None:
        self.completed += 1
        now = time.monotonic()
        if elapsed_sec is None:
            elapsed_sec = max(0.01, now - self.last_job_at)
        self.last_job_at = now
        if self.avg_job_sec is None:
            self.avg_job_sec = float(elapsed_sec)
        else:
            self.avg_job_sec = (1 - self.alpha) * self.avg_job_sec + self.alpha * float(elapsed_sec)

    def eta_remaining_sec(self) -> float | None:
        if self.completed >= self.total or self.total <= 0:
            return 0.0
        if self.avg_job_sec is None or self.completed < self.min_samples:
            return None
        remaining = self.total - self.completed
        return (remaining * self.avg_job_sec) / max(self.workers, 1)

    def format_line(self) -> str:
        elapsed = time.monotonic() - self.started_at
        eta_sec = self.eta_remaining_sec()
        eta_part = "ETA —" if eta_sec is None else f"ETA ~{format_duration(eta_sec)}"
        avg_part = ""
        if self.avg_job_sec is not None and self.completed > 0:
            avg_part = f" · ~{self.avg_job_sec:.1f} s/row"
        return (
            f"elapsed {format_duration(elapsed)} · {eta_part} · "
            f"{self.completed} of {self.total}{avg_part} · {self.workers} worker(s)"
        )
