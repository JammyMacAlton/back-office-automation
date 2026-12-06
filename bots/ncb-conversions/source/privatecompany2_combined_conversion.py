"""
PrivateCompany2 Combined Conversion Bot (Auto + Home) — 8.10.45 restore Plaid silent continue to card form

Faithful rebuild from PrivateCompany2_Auto_Conversion.exe (privatecompany2_auto_address_warning_retry.py)
and PrivateCompany2_Home_Conversion.exe (Conversion BOT.py). Detects mode from CSV headers,
or use a mixed file with Policy Type = Auto | Home per row.

Place config.txt next to this script (or the frozen EXE):
  [CREDENTIALS]
  email=...
  password=...
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import sys
import time
import threading
import traceback
import unicodedata
from configparser import ConfigParser
from datetime import datetime, timedelta
from difflib import get_close_matches
from html import unescape
from queue import Empty, Queue

import pandas as pd
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC

from memory_stats import (
    get_memory_stats,
    get_cpu_percent,
    recommended_max_workers,
    startup_advisory,
    format_ram_strip,
    format_system_dashboard,
)
from conversion_gui_layout import build_modern_ui
from conversion_runner import run_conversion
# Popup guard (applied 2026-10-16, default log_only): pure helpers, see popup_guard.py
from popup_guard import (
    DEFAULT_MODE as POPUP_GUARD_DEFAULT_MODE,
    ERROR_TYPE as POPUP_GUARD_ERROR_TYPE,
    contact_prefill_conflict as _pg_prefill_conflict,
    decide_yes as _pg_decide_yes,
    looks_like_found_customer_text as _pg_is_found_text,
    name_key as _pg_name_key,
    names_match as _pg_names_match,
)
from store3_term_options import (
    apply_auto_special_term_select,
    format_term_select_failure,
    parse_privatecompany2_term_months,
    protection_to_pc2_pcoa_label,
    store3_auto_list_term_matches,
    STORE3_DEALER_SLUG,
)
from qol_helpers import (
    classify_privatecompany2_page_dump,
    read_conversion_input_csv,
    CARD_NOT_UPDATED_ERROR_TYPE,
    CARD_NOT_UPDATED_MESSAGE,
    EMAIL_FALLBACK_ERROR_TYPE,
    INVALID_ACH_ERROR_TYPE,
    LOAN_ID_CAPTURE_ERROR_TYPE,
    LOAN_ID_ERROR_TOKEN,
    PAYMENT_METHOD_ACH,
    PAYMENT_METHOD_CARD,
    PAYMENT_METHOD_CARD_NOT_UPDATED,
    PAYMENT_METHOD_PROVIDE_LATER,
    ACH_ACCOUNT_TYPE_CHECKING,
    ACH_ACCOUNT_TYPE_SAVINGS,
    ACH_SAVINGS_AS_CHECKING_NOTE,
    ach_account_type_from_row,
    select_ach_account_type_option,
    LoanIdClaimTracker,
    PaymentResult,
    ach_bank_name_from_row,
    apply_privatecompany1_row_corrections,
    apply_pre_attempt_row_normalization,
    build_payment_failure_result,
    cell_phone_fallback_emails,
    format_email_fallback_error_message,
    format_email_fallback_note,
    format_loan_id_capture_error_message,
    is_live_autofix_eligible,
    next_cell_phone_fallback_email,
    _payment_error_email_fixable,
    _lookup_city_from_zip,
    CITY_ERROR_TYPES,
    CITY_NOT_SET_ERROR_TYPE,
    payment_cvv_from_row,
    resolve_conversion_payment_method,
    row_ach_account_digits,
    row_ach_transit_digits,
    MONTHLY_PAYMENT_EXCEEDS_LIMIT_ERROR_TYPE,
    PAYMENT_SCHEDULE_MISMATCH_ERROR_TYPE,
    PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE,
    PRIVATECOMPANY2_SCHEDULE_RECAST_ERROR_TYPE,
    ALREADY_CONVERTED_ERROR_TYPE,
    APPLIED_PAYMENT_SCHEDULE_SCRAPE_JS,
    expected_payment_schedule_finance_months,
    format_plan_unavailable_message,
    pick_matching_protection_label,
    preferred_applied_schedule_monthly,
    preferred_applied_schedule_term,
    protection_selection_matches_csv,
    validate_ach_csv,
    validate_applied_payment_schedule,
    validate_auto_mileage_privatecompany2_cap,
    validate_card_number_csv,
    validate_monthly_payment_cap,
    validate_payment_schedule_csv_fields,
    validate_payment_schedule_readback,
)
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    ElementClickInterceptedException,
    UnexpectedAlertPresentException,
    StaleElementReferenceException,
    WebDriverException,
    InvalidSessionIdException,
)

# ---------------------------------------------------------------------------
# Constants recovered from the EXEs
# ---------------------------------------------------------------------------

SLOW_SECONDS_DEFAULT = 1.4
PAUSE_CEILING_DEFAULT = 1.5  # QoL-03 max step delay
TYPE_CHAR_DELAY = 0.05  # pause between keystrokes when filling fields
MANUAL_EMAIL_GRACE_SECONDS = 30
# FS-B39: cap Protection Information poll; recover when still on Customer Info.
PROTECTION_INFO_CLEAR_MAX_SEC = 90.0
CONTACT_RECOVERY_MODAL_ROUNDS = 3
PROTECTION_NEXT_FAIL_RECOVER_THRESHOLD = 3

PRIVATECOMPANY2_SIGNIN_URL = "https://www.privatecompany2.example.com/users/sign_in"
# 8.16.19: login guard. 11/16 run: workers 9 and 10 never got a PrivateCompany2 session (sign_in only
# waited a flat 3s and never checked), then every quote they opened bounced to the login page
# and timed out as step1_timeout. Now: logins are one-at-a-time across workers with a gap,
# each login is verified (retried if it does not stick), and a worker that lands on the login
# page mid-run signs back in and retries the same quote instead of failing it.
PRIVATECOMPANY2_LOGGED_OUT_ERROR_TYPE = "privatecompany2_logged_out"
PRIVATECOMPANY2_LOGIN_FAILED_ERROR_TYPE = "privatecompany2_login_failed"
PRIVATECOMPANY2_LOGIN_ATTEMPTS = 3
PRIVATECOMPANY2_LOGIN_VERIFY_SECONDS = 30
PRIVATECOMPANY2_LOGIN_GAP_SECONDS = 4.0  # min gap between two workers' logins on the shared account
_PRIVATECOMPANY2_LOGIN_LOCK = threading.Lock()
_PRIVATECOMPANY2_LAST_LOGIN_AT = [0.0]
PRIVATECOMPANY2_STORE_SLUGS = {
    "2": "<dealer-store-2>",
    "3": "<dealer-store-3>",
}
DEFAULT_PRIVATECOMPANY2_STORE = "2"
QUOTE_URL_AUTO = "https://www.privatecompany2.example.com/dealers/<dealer-store-2>/quotes/new"
QUOTE_URL_HOME = "https://www.privatecompany2.example.com/dealers/<dealer-store-2>/home_warranty/quotes/new"
LOAN_ID_URL_RE = re.compile(r"/loans/(\d+)(?:[/?#]|$)")
DEALER_LOANS_LIST_URL = QUOTE_URL_AUTO.rsplit("/quotes/", 1)[0] + "/loans"
LOAN_AMOUNT_TOLERANCE_PCT = 0.15
LOAN_AMOUNT_TOLERANCE_ABS = 250.0
LOAN_LIST_FAST_POLL_SEC = 45.0  # search + page-1 polling before the one deep scan
LOAN_LIST_POLL_INTERVAL_SEC = 2.0
VIN_SEARCH_ATTEMPTS = 4  # 8.16.17 step 2a: up to 4 VIN searches ...
VIN_SEARCH_MAX_SEC = 15.0  # ... or 15s, whichever comes first
MAX_VIN_DETAIL_LOOKUPS = 30
MAX_LOANS_LIST_PAGES = 5
POST_RUN_EXTRA_LOANS_LIST_PAGES = 5
THANK_YOU_WAIT_SEC = 40.0
THANK_YOU_CAPTURE_WAIT_SEC = 8.0
THANK_YOU_CAPTURE_WAIT_HOME_SEC = 20.0
PAYMENT_SUBMIT_VERIFY_SEC = 15.0  # PrivateCompany2 can take several seconds to clear the form after Finalize

# 8.16.18: already-converted pre-check. Before a quote is started, look for an ACTIVE PrivateCompany2 loan
# on the same VIN (Auto) or the same customer + policy # and skip the quote instead of re-trying it.
ACTIVE_PRIVATECOMPANY2_LOAN_STATUSES = frozenset(
    {
        "funded",
        "booked",
        "late",
        "awaiting_paperwork",
        "awaiting_funding",
        "pending_cancellation",
        "pending_dealer_cancellation",
    }
)
# Loans-list status line (display text, lowercased, punctuation -> space) -> PrivateCompany2 status.
PRIVATECOMPANY2_STATUS_LABELS = {
    "funded": "funded",
    "booked": "booked",
    "late": "late",
    "awaiting paperwork": "awaiting_paperwork",
    "pending paperwork": "awaiting_paperwork",
    "awaiting funding": "awaiting_funding",
    "pending funding": "awaiting_funding",
    "pending cancellation": "pending_cancellation",
    "pending dealer cancellation": "pending_dealer_cancellation",
    "paid": "paid",
    "paid off": "paid",
    "flat cancel": "flat_cancel",
    "flat cancelled": "flat_cancel",
    "flat canceled": "flat_cancel",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}
# Owner 11/02: a non-cancelled loan on this quote counts as existing (paid too); unknown never does.
PRECHECK_EXISTING_STATUSES = ACTIVE_PRIVATECOMPANY2_LOAN_STATUSES | {"paid"}
PRECHECK_MAX_DETAIL_LOOKUPS = 4
PRECHECK_CREATED_GRACE_DAYS = 1  # loan must be created on/after Effective Date (1 day for time zones)

REQUIRED_HEADERS_AUTO = (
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
    "Protection",
    "Term",
    "Cost",
    "Payment Day",
    "Cell Phone",
    "Email",
    "Name On Card",
    "Card Number",
    "Expiration Month",
    "Year",
    "CVV",
)

# Note: original Home bot used header spelling "Apt/Suit/Unit" (missing 'e')
REQUIRED_HEADERS_HOME = (
    "Customer First Name",
    "Customer Last Name",
    "Address",
    "Apt/Suit/Unit",
    "Customer Zip Code",
    "City",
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
    "Payment Day",
    "Cell Phone",
    "Email",
    "Name On Card",
    "Card Number",
    "Expiration Month",
    "Year",
    "CVV",
)

# Optional Home-only column (blank → select "Today" on Coverage Start Date)
OPTIONAL_HEADERS_HOME = ("Effective Date",)

# Combined Auto+Home CSV: use "Policy Type" = Auto | Home per row
POLICY_TYPE_HEADERS = ("Policy Type", "Plan", "Plan Type")

# Accept common export spellings; do not include "Plan" / "Plan Type" (used for Policy Type column).
PROTECTION_HEADERS = (
    "Protection",
    "Protections",
    "Protection Name",
    "Plan Name",
    "Warranty Plan",
)

# Home protections page — 2nd dropdown (select.coverage-names-select). Cell 0/blank → first real option.
COVERAGE_DROPDOWN_HEADERS = (
    "Coverage_DropDown",
    "Coverage",
    "coverage_dropdown",
)

REQUIRED_HEADERS_COMMON = (
    "Customer First Name",
    "Customer Last Name",
    "Address",
    "Customer Zip Code",
    "City",
    "Protection",
    "Term",
    "Cost",
    "Payment Day",
    "Cell Phone",
    "Email",
    "Name On Card",
    "Card Number",
    "Expiration Month",
    "Year",
    "CVV",
)

REQUIRED_HEADERS_AUTO_ONLY = (
    "State",
    "VIN",
    "Mileage",
    "Unit Type",
)

REQUIRED_HEADERS_HOME_ONLY = (
    "Number of Bedrooms",
    "Number of Bathrooms",
    "Square Footage",
    "Year of Construction",
    "Property Type",
)

PROTECTION_OPTIONS_AUTO = (
    "PrivateCompany Autoplan 2 - EPT",
    "PrivateCompany Exclusionary - Autoplan 3",
    "PrivateCompany Autoplan 6 - Standard",
    "PrivateCompany Stated - Autoplan 4",
    "PrivateCompany Autoplan 5 +",
    "PrivateCompany Autoplan 5",
)

PROTECTION_OPTIONS_HOME = (
    "PrivateCompany Home Homeplan 1",
    "PrivateCompany Home Homeplan 2",
    "PrivateCompany Home (WA) Homeplan 2",
    "PrivateCompany Home (WA) Homeplan 1",
    "PrivateCompany Home Homeplan 3",
    "PrivateCompany Home Homeplan 3 WA",
    "PrivateCompany Home Homeplan 4",
    "PrivateCompany Home Homeplan 4 WA",
    "PrivateCompany Home Electronics",
    "PrivateCompany Home Electronics WA",
)

_KNOWN_PROTECTION_LABELS = PROTECTION_OPTIONS_HOME + PROTECTION_OPTIONS_AUTO
_PRODUCT_TAB_LINK_SEL = 'a[href="#products"]'
_PRODUCT_TOOLTIP_SEL = "div.description-tooltip"

DEDUCTIBLE_TRIGGER_NAMES = (
    "privatecompany home homeplan 3",
    "privatecompany home homeplan 3 wa",
    "privatecompany home homeplan 4",
    "privatecompany home homeplan 4 wa",
    "privatecompany home electronics",
    "privatecompany home electronics wa",
)

TERM_VISIBLE_LABELS = {
    "36": "36 Month/250,000",
    "48": "48 Month/250,000",
    "60": "60 Month/250,000",
}

APT_DESIGNATORS = (
    "#", "APT", "BLDG", "BSMT", "LOT", "STE", "TRLR", "UNIT", "DEPT", "FL",
    "FRNT", "HNGR", "KEY", "LBBY", "LOWR", "OFC", "PH", "PIER", "REAR", "RM",
    "SIDE", "SLIP", "SPC", "STOP", "UPPR",
)
# Address-line inference when Apt column is blank or parses invalid (FS-B18).
ADDRESS_INFERENCE_DESIGNATORS = ("APT", "UNIT", "#", "LOT", "STE", "BLDG")
PRIMARY_APT_DESIGNATORS = ADDRESS_INFERENCE_DESIGNATORS  # backwards compat
APT_COLUMN_HEADERS = ("Apt/Suite/Unit", "Apt/Suit/Unit")
# Order does not pick winner — rightmost match in the string wins (E5).
_ADDRESS_APT_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:apt|apartment)\.?\s*(\S+(?:\s+\S+)*)", "APT"),
    (r"\bunit\.?\s*(\S+(?:\s+\S+)*)", "UNIT"),
    (r"#\s*(\S+)", "#"),
    (r"\blot\b\.?\s+(\S+(?:\s+\S+)*)", "LOT"),
    (r"\b(?:suite|ste)\.?\s+(\S+(?:\s+\S+)*)", "STE"),
    (r"\b(?:bldg|building)\.?\s+(\S+(?:\s+\S+)*)", "BLDG"),
)


# ---------------------------------------------------------------------------
# Mode detection
# ---------------------------------------------------------------------------

try:
    # Bounded browser shutdown: driver.quit() can block forever on a wedged
    # Chrome, which hangs the worker, orphans the window, and stops the run
    # reaching _finish() (no summary, no cleanup, no SMS).
    from command_center.safe_quit import bind_safe_quit
except ImportError:  # packaged / standalone contexts without the hub on path
    def bind_safe_quit(driver, timeout=8.0, log=None):
        import threading
        if driver is None or getattr(driver, "_safe_quit_bound", False):
            return driver
        _orig = driver.quit
        def _bounded():
            done = threading.Event()
            def _q():
                try:
                    _orig()
                except Exception:
                    pass
                finally:
                    done.set()
            threading.Thread(target=_q, daemon=True).start()
            done.wait(timeout)
        try:
            driver.quit = _bounded
            driver._safe_quit_bound = True
        except Exception:
            pass
        return driver


def _policy_type_column(columns) -> str | None:
    cols = [str(c).strip() for c in columns]
    lower_map = {c.lower(): c for c in cols}
    for name in POLICY_TYPE_HEADERS:
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    return None


def detect_mode(columns) -> str:
    """Return 'auto', 'home', or 'mixed' based on CSV column headers."""
    cols = {str(c).strip() for c in columns}
    if _policy_type_column(columns):
        return "mixed"
    auto_markers = {"VIN", "Mileage", "Unit Type"}
    home_markers = {
        "Year of Construction",
        "Square Footage",
        "Number of Bedrooms",
        "Number of Bathrooms",
        "Property Type",
    }
    auto_hits = len(cols & auto_markers)
    home_hits = len(cols & home_markers)
    if home_hits >= 2 and home_hits > auto_hits:
        return "home"
    if auto_hits >= 2:
        return "auto"
    if "VIN" in cols:
        return "auto"
    if "Year of Construction" in cols or "Property Type" in cols:
        return "home"
    raise ValueError(
        "Could not detect CSV type. Auto needs VIN/Mileage/Unit Type; "
        "Home needs Year of Construction / Square Footage / Bedrooms / etc. "
        "Or add a Policy Type column (Auto/Home) for a mixed file."
    )


def resolve_row_mode(row) -> str:
    """Resolve Auto vs Home for one mixed-file row via Policy Type (or VIN/property fallback)."""
    for key in POLICY_TYPE_HEADERS:
        raw = str(row.get(key, "") or "").strip().lower()
        if not raw or raw in ("nan", "none", "null"):
            continue
        if raw in ("auto", "automobile", "vehicle", "car", "auto warranty", "automotive"):
            return "auto"
        if raw in ("home", "home warranty", "hw", "property", "warranty home"):
            return "home"
        if "auto" in raw and "home" not in raw:
            return "auto"
        if "home" in raw:
            return "home"
        raise ValueError(f"Unknown Policy Type '{row.get(key)}' (use Auto or Home)")

    vin = str(row.get("VIN", "") or "").strip()
    yoc = str(row.get("Year of Construction", "") or "").strip()
    if vin and not yoc:
        return "auto"
    if yoc and not vin:
        return "home"
    raise ValueError(
        "Mixed CSV row needs Policy Type = Auto or Home "
        "(or fill VIN for Auto / Year of Construction for Home)."
    )


def required_headers_for(mode: str):
    if mode == "auto":
        return REQUIRED_HEADERS_AUTO
    if mode == "home":
        return REQUIRED_HEADERS_HOME
    # mixed: Policy Type + shared + both specialty column sets present on the sheet
    return (
        ("Policy Type",)
        + REQUIRED_HEADERS_COMMON
        + REQUIRED_HEADERS_AUTO_ONLY
        + REQUIRED_HEADERS_HOME_ONLY
    )


def resolve_dealer_slug(store: str = "") -> str:
    """Map PRIVATECOMPANY2_STORE 2|3 (or env PRIVATECOMPANY2_STORE) to dealer URL slug."""
    key = str(store or os.environ.get("PRIVATECOMPANY2_STORE", DEFAULT_PRIVATECOMPANY2_STORE)).strip()
    slug = PRIVATECOMPANY2_STORE_SLUGS.get(key)
    if not slug:
        raise ValueError(f"Unknown PRIVATECOMPANY2_STORE {key!r} — use 2 or 3")
    return slug


def dealer_base_url(dealer_slug: str) -> str:
    return f"https://www.privatecompany2.example.com/dealers/{dealer_slug}"


def quote_url_for(mode: str, dealer_slug: str = "") -> str:
    slug = dealer_slug or resolve_dealer_slug()
    base = dealer_base_url(slug)
    if mode == "auto":
        return f"{base}/quotes/new"
    return f"{base}/home_warranty/quotes/new"


def dealer_loans_list_url(dealer_slug: str = "") -> str:
    return dealer_base_url(dealer_slug or resolve_dealer_slug()) + "/loans"


def strip_column_names(df):
    """Strip header whitespace and rename stray '0' header to Coverage_DropDown."""
    rename = {}
    used = set()
    for c in list(df.columns):
        s = str(c).strip()
        if s in ("0", "0.0"):
            s = "Coverage_DropDown"
        if s in used:
            continue
        if s != c:
            rename[c] = s
        used.add(s)
    return df.rename(columns=rename) if rename else df


def normalize_apt_columns(df):
    """Prefer Apt/Suite/Unit; keep Apt/Suit/Unit alias for Home fills."""
    got = {str(c).strip() for c in df.columns}
    if "Apt/Suite/Unit" in got and "Apt/Suit/Unit" not in got:
        # Home code also reads Apt/Suite/Unit; rename only for pure-home legacy files later if needed
        pass
    if "Apt/Suit/Unit" in got and "Apt/Suite/Unit" not in got:
        df = df.rename(columns={"Apt/Suit/Unit": "Apt/Suite/Unit"})
    return df


def normalize_protection_column(df):
    """Rename first matching protection-plan alias to canonical Protection header."""
    cols = [str(c).strip() for c in df.columns]
    if "Protection" in cols:
        return df
    policy_col = _policy_type_column(df.columns)
    lower_map = {c.lower(): c for c in cols}
    for alias in PROTECTION_HEADERS:
        if alias == "Protection":
            continue
        src = lower_map.get(alias.lower())
        if not src:
            continue
        if policy_col and src == policy_col:
            continue
        return df.rename(columns={src: "Protection"})
    return df


def normalize_coverage_dropdown_column(df):
    """Rename legacy Coverage header to canonical Coverage_DropDown."""
    cols = [str(c).strip() for c in df.columns]
    if "Coverage_DropDown" in cols:
        return df
    lower_map = {c.lower(): c for c in cols}
    for alias in COVERAGE_DROPDOWN_HEADERS:
        if alias == "Coverage_DropDown":
            continue
        src = lower_map.get(alias.lower())
        if src:
            return df.rename(columns={src: "Coverage_DropDown"})
    return df


def normalize_input_columns(df):
    """Strip headers, map coverage/protection aliases, then apt aliases."""
    df = strip_column_names(df)
    df = normalize_apt_columns(df)
    df = normalize_coverage_dropdown_column(df)
    df = normalize_protection_column(df)
    return normalize_customer_field_values(df)


def _format_missing_headers(missing: list[str], got: set[str]) -> list[str]:
    """Turn bare missing header names into operator-friendly messages."""
    if not missing:
        return missing
    preview = ", ".join(sorted(got)[:14])
    if len(got) > 14:
        preview += ", …"
    out: list[str] = []
    for h in missing:
        if h == "Protection":
            out.append(
                'Missing column "Protection" — warranty plan name per row '
                f'(e.g. PrivateCompany Home Homeplan 1). Your headers: {preview or "(none)"}'
            )
        else:
            out.append(h)
    return out


def validate_headers(df, mode: str) -> list[str]:
    """Return list of missing header names for the chosen file mode."""
    df = normalize_input_columns(df)
    got = {str(c).strip() for c in df.columns}
    if mode == "mixed":
        missing = []
        if not _policy_type_column(df.columns):
            missing.append("Policy Type")
        for h in REQUIRED_HEADERS_COMMON:
            if h not in got:
                missing.append(h)
        if "Apt/Suite/Unit" not in got and "Apt/Suit/Unit" not in got:
            missing.append("Apt/Suite/Unit")
        for h in REQUIRED_HEADERS_AUTO_ONLY + REQUIRED_HEADERS_HOME_ONLY:
            if h not in got:
                missing.append(h)
        return _format_missing_headers(missing, got)

    required = required_headers_for(mode)
    if mode == "home":
        # Accept Apt/Suite/Unit as alias for Apt/Suit/Unit; legacy Coverage header name
        check_got = set(got)
        if "Apt/Suite/Unit" in check_got:
            check_got.add("Apt/Suit/Unit")
        if "Coverage" in check_got:
            check_got.add("Coverage_DropDown")
        missing = [h for h in required if h not in check_got]
        return _format_missing_headers(missing, got)
    missing = [h for h in required if h not in got]
    return _format_missing_headers(missing, got)


_MIXED_ROW_FAIL_SUFFIX = " — row will FAIL without opening PrivateCompany2"


def validate_mixed_row(row: dict) -> str | None:
    """Per-row mixed CSV preflight. None when OK; else short operator message (no row number)."""
    try:
        row_mode = resolve_row_mode(row)
    except ValueError as exc:
        return str(exc)
    needed = REQUIRED_HEADERS_AUTO_ONLY if row_mode == "auto" else REQUIRED_HEADERS_HOME_ONLY
    blank = [h for h in needed if not str(row.get(h, "") or "").strip()]
    if blank:
        return f"blank required → {', '.join(blank)}"
    if row_mode == "auto":
        mile_err = validate_auto_mileage_privatecompany2_cap(row)
        if mile_err:
            return mile_err
    pay_method = resolve_conversion_payment_method(row)
    if pay_method == PAYMENT_METHOD_ACH:
        ach_err = validate_ach_csv(row)
        return ach_err
    card_err = validate_card_number_csv(row.get("Card Number", ""))
    if card_err:
        return card_err
    sched_err = validate_payment_schedule_csv_fields(row)
    if sched_err:
        return sched_err
    return None


def validate_mixed_rows(df) -> list[str]:
    """Per-row required-field checks for mixed files. Returns human-readable issues."""
    issues = []
    for i, (_, row_series) in enumerate(df.iterrows(), start=2):  # header is row 1
        row = {k: ("" if pd.isna(v) else v) for k, v in row_series.to_dict().items()}
        err = validate_mixed_row(row)
        if not err:
            continue
        try:
            row_mode = resolve_row_mode(row)
        except ValueError:
            issues.append(f"Row {i}: {err}{_MIXED_ROW_FAIL_SUFFIX}")
            continue
        issues.append(f"Row {i} ({row_mode}): {err}{_MIXED_ROW_FAIL_SUFFIX}")
    return issues


def find_config_path() -> str | None:
    from command_center.hub_bot_paths import config_search_paths

    for path in config_search_paths(__file__):
        if os.path.exists(path):
            return os.path.abspath(str(path))
    return None



SAMPLE_TEMPLATES = {
    "auto": "sample_auto_input.csv",
    "home": "sample_home_input.csv",
    "mixed": "sample_combined_input.csv",
}


def find_samples_dir() -> str | None:
    """Folder containing Auto/Home/Mixed CSV templates (bundled, next to exe, or Python_Source)."""
    candidates: list[str] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "Samples"))
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.append(os.path.join(exe_dir, "Samples"))
        candidates.append(os.path.join(exe_dir, "..", "Samples"))
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.extend(
        [
            os.path.join(here, "Samples"),
            os.path.join(here, "..", "Samples"),
            os.path.join(os.getcwd(), "Samples"),
        ]
    )
    seen: set[str] = set()
    for raw in candidates:
        p = os.path.normpath(os.path.abspath(raw))
        if p in seen:
            continue
        seen.add(p)
        if os.path.isdir(p):
            return p
    return None




def ensure_samples_dir() -> str | None:
    """Return Samples folder, materializing next to the exe from bundled copy if needed."""
    found = find_samples_dir()
    if found:
        return found
    if not getattr(sys, "frozen", False):
        return None
    meipass = getattr(sys, "_MEIPASS", None)
    bundled = os.path.join(meipass, "Samples") if meipass else None
    if not bundled or not os.path.isdir(bundled):
        return None
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    target = os.path.join(exe_dir, "Samples")
    try:
        if os.path.isdir(target):
            shutil.rmtree(target)
        shutil.copytree(bundled, target)
        return target if os.path.isdir(target) else None
    except OSError:
        return bundled if os.path.isdir(bundled) else None

def resolve_sample_template(kind: str) -> str | None:
    name = SAMPLE_TEMPLATES.get(str(kind or "").strip().lower())
    if not name:
        return None
    samples = ensure_samples_dir() or find_samples_dir()
    if not samples:
        return None
    sample_path = os.path.join(samples, name)
    return sample_path if os.path.isfile(sample_path) else None

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def get_pause_ceiling() -> float:
    try:
        return float(os.environ.get("BOT_PAUSE_SECONDS", PAUSE_CEILING_DEFAULT))
    except (TypeError, ValueError):
        return PAUSE_CEILING_DEFAULT


_pause_driver = threading.local()


def _bind_pause_driver(driver) -> None:
    _pause_driver.current = driver


def _pause(mult: float = 1.0, kind: str = "postback") -> None:
    """QoL-04 — drawer max is ceiling; poll PrivateCompany2/PrivateCompany1 settle when driver is bound."""
    ceiling = get_pause_ceiling() * mult
    driver = getattr(_pause_driver, "current", None)
    try:
        from command_center.selenium_pause import step_delay

        step_delay(ceiling, driver, kind=kind if driver else "ui")
    except ImportError:
        if ceiling > 0:
            time.sleep(ceiling)


def _pause_at_least(seconds: float, mult: float = 1.0, kind: str = "postback") -> None:
    """Pause with a hard floor so a low step delay cannot outrun PrivateCompany2 AJAX."""
    ceiling = max(float(seconds), get_pause_ceiling() * mult)
    driver = getattr(_pause_driver, "current", None)
    try:
        from command_center.selenium_pause import step_delay

        step_delay(ceiling, driver, kind=kind if driver else "ui")
    except ImportError:
        time.sleep(ceiling)


def only_digits(s) -> str:
    return "".join(ch for ch in str(s) if ch.isdigit())


def is_placeholder_zero(val) -> bool:
    """True for export placeholders like 0 / 0.00 that mean 'blank', not a real value."""
    s = str(val or "").strip().replace(",", "").replace("$", "")
    return s in ("0", "0.0", "0.00", "0.000")


def cell_or_blank(val) -> str:
    s = str(val or "").strip()
    if not s or s.lower() in ("nan", "none", "null", "nat"):
        return ""
    if is_placeholder_zero(s):
        return ""
    return s


def coverage_dropdown_csv_value(row) -> str:
    """Return explicit Coverage_DropDown text, or '' when CSV is 0/blank (auto-select first option)."""
    return cell_or_blank(row_get_ci(row, *COVERAGE_DROPDOWN_HEADERS))


def normalize_us_zip(raw) -> str:
    digits = only_digits(raw)
    if len(digits) == 4:
        digits = "0" + digits
    return digits[:5] if len(digits) >= 5 else digits


def normalize_customer_first_name(raw) -> str:
    """PrivateCompany2 first name allows letters/spaces only — drop '&' and co-owner suffix."""
    s = str(raw or "").strip()
    if "&" in s:
        s = s.split("&", 1)[0].strip()
    return re.sub(r"\s+", " ", s)


def auto_term_months_for_protections(term_raw) -> str:
    """Map CSV Term to Auto protections dropdown key (35 → 36, same as Home fallback)."""
    m = re.search(r"\d+", str(term_raw or "").strip())
    months = m.group(0) if m else "36"
    if months == "35":
        return "36"
    return months


def normalize_customer_field_values(df):
    """Normalize first names and zip codes on the dataframe after header aliasing."""
    df = df.copy()
    col_map = {str(c).strip().lower(): c for c in df.columns}
    first_col = col_map.get("customer first name") or col_map.get("first name")
    zip_col = col_map.get("customer zip code")
    if first_col is not None:
        df[first_col] = df[first_col].map(normalize_customer_first_name)
    if zip_col is not None:
        df[zip_col] = df[zip_col].map(normalize_us_zip)
    return df


def _apt_designator_valid(designator: str | None) -> bool:
    return bool(designator and designator in APT_DESIGNATORS)


def split_apt_designator(raw):
    """Split Apt column value into PrivateCompany2 secondary_unit_designators + address_2_number."""
    s = str(raw or "").strip()
    if not s:
        return None, None
    s_up = s.upper().replace("# ", "#")
    if re.match(r"^SUITE\b", s_up):
        rest = re.sub(r"^suite\.?\s*", "", s, flags=re.I).strip(" -#")
        return "STE", rest or None
    if re.match(r"^BUILDING\b", s_up):
        rest = re.sub(r"^building\.?\s*", "", s, flags=re.I).strip(" -#")
        return "BLDG", rest or None
    for d in sorted(APT_DESIGNATORS, key=len, reverse=True):
        if d == "#":
            if s_up == "#" or s_up.startswith("#"):
                rest = s_up[1:].strip(" -")
                return "#", rest or None
            continue
        if s_up == d or s_up.startswith(d + " ") or s_up.startswith(d):
            rest = s[len(d) :].strip(" -#")
            return d, rest or None
    parts = s.split(None, 1)
    if len(parts) == 1:
        token = parts[0]
        if token.isdigit():
            return "#", token
        return "#", token
    first = parts[0]
    if first.upper() in APT_DESIGNATORS:
        return first.upper(), parts[1]
    if re.match(r"^\d", first):
        return "APT", s
    return first.upper(), parts[1]


def _norm_apt_token(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _apt_unit_tokens_match(a: str, b: str) -> bool:
    return _norm_apt_token(a) == _norm_apt_token(b)


def _last_address_unit_match(address: str) -> tuple[str | None, str | None, re.Match[str] | None]:
    """Rightmost FS-B18 unit clause in Address (E5 — last wins)."""
    addr = str(address or "").strip()
    if not addr:
        return None, None, None
    best: tuple[str, str, re.Match[str]] | None = None
    for pattern, designator in _ADDRESS_APT_PATTERNS:
        if designator not in ADDRESS_INFERENCE_DESIGNATORS:
            continue
        for match in re.finditer(pattern, addr, flags=re.IGNORECASE):
            number = str(match.group(1) or "").strip(" ,.")
            if not number:
                continue
            if best is None or match.start() >= best[2].start():
                best = (designator, number, match)
    if best is None:
        return None, None, None
    return best[0], best[1], best[2]


def parse_apt_from_address(address: str) -> tuple[str | None, str | None]:
    """Extract unit designator from Address when Apt column is blank or invalid (FS-B18)."""
    designator, number, _ = _last_address_unit_match(address)
    return designator, number


def strip_apt_clause_from_address(address: str) -> str:
    """Remove trailing unit clause from Address line 1 when unit fields are filled (FS-B18)."""
    addr = str(address or "").strip()
    if not addr:
        return addr
    _, _, last_match = _last_address_unit_match(addr)
    if last_match is None:
        return addr
    cleaned = (addr[: last_match.start()] + addr[last_match.end() :]).strip(" ,.")
    return cleaned or addr


def street_address_line1(row) -> str:
    """Address line 1 for Step 1 — street only when apt/unit will go in secondary fields."""
    address = cell_or_blank(row_get_ci(row, "Address", "address_1", "address"))
    designator, number, _source = resolve_apt_parts(row)
    if _apt_designator_valid(designator) and number:
        stripped = strip_apt_clause_from_address(address)
        if stripped != address:
            return stripped
    return address


def resolve_apt_parts(row) -> tuple[str | None, str | None, str]:
    """Return (designator, number, source) where source is column, address, column+address, or none."""
    apt_raw = cell_or_blank(row_get_ci(row, *APT_COLUMN_HEADERS))
    address = cell_or_blank(row_get_ci(row, "Address", "address_1", "address"))

    col_designator: str | None = None
    col_number: str | None = None
    if apt_raw:
        col_designator, col_number = split_apt_designator(apt_raw)
        if not (_apt_designator_valid(col_designator) and col_number):
            col_designator, col_number = None, None

    addr_designator, addr_number = (
        parse_apt_from_address(address) if address else (None, None)
    )

    if col_designator and col_number:
        apt_raw_up = apt_raw.strip().upper()
        if (
            col_designator == "#"
            and not apt_raw_up.startswith("#")
            and addr_designator in ("APT", "UNIT")
            and addr_number
            and _apt_unit_tokens_match(col_number, addr_number)
        ):
            return addr_designator, col_number, "column+address"
        return col_designator, col_number, "column"

    if addr_designator and addr_number and _apt_designator_valid(addr_designator):
        return addr_designator, addr_number, "address"

    return None, None, "none"


def normalize_cost_for_typing(raw) -> str:
    s = cell_or_blank(raw).replace("$", "").replace(",", "")
    if not s:
        return ""
    try:
        val = float(s)
    except ValueError:
        digits = []
        dot = False
        for ch in s:
            if ch.isdigit():
                digits.append(ch)
            elif ch == "." and not dot:
                digits.append(ch)
                dot = True
        joined = "".join(digits)
        if not joined:
            return ""
        try:
            val = float(joined)
        except ValueError:
            return ""
    if val <= 0:
        return ""
    return f"{val:.2f}"


def normalize_effective_date_mmddyyyy(raw) -> str | None:
    """Return mm/dd/yyyy or None if blank/unusable (caller should pick Today)."""
    s = str(raw or "").strip()
    if not s or s.lower() in ("nan", "none", "null", "nat"):
        return None
    s = s.replace("-", "/").replace(".", "/")
    parts = [p.strip() for p in s.split("/") if p.strip()]
    if len(parts) != 3:
        # try YYYYMMDD
        digits = only_digits(s)
        if len(digits) == 8:
            return f"{digits[4:6]}/{digits[6:8]}/{digits[0:4]}"
        return None
    a, b, c = parts
    # yyyy/mm/dd vs mm/dd/yyyy
    if len(a) == 4:
        yyyy, mm, dd = a, b, c
    else:
        mm, dd, yyyy = a, b, c
        if len(yyyy) == 2:
            yyyy = "20" + yyyy
    try:
        return f"{int(mm):02d}/{int(dd):02d}/{int(yyyy):04d}"
    except ValueError:
        return None


def row_get_ci(row, *names):
    """Case-insensitive column get from a dict-like row."""
    if hasattr(row, "get"):
        for n in names:
            if n in row:
                return row.get(n)
        lower_map = {str(k).strip().lower(): k for k in row.keys()}
        for n in names:
            key = lower_map.get(str(n).strip().lower())
            if key is not None:
                return row.get(key)
    return None


def loan_id_from_url(url: str) -> str:
    """Extract numeric PrivateCompany2 loan ID from a URL or path fragment."""
    if not url:
        return ""
    match = LOAN_ID_URL_RE.search(str(url))
    return match.group(1) if match else ""


def loan_detail_url(account: str, dealer_slug: str = "") -> str:
    digits = re.sub(r"\D", "", str(account or ""))
    if not digits:
        return ""
    base = dealer_base_url(dealer_slug or resolve_dealer_slug())
    return f"{base}/loans/{digits}"


def csv_vin(row: dict) -> str:
    return re.sub(r"\s+", "", str(row_get_ci(row, "VIN", "vin") or "").strip().upper())


def capture_loan_id_from_thank_you_page(driver, log=None) -> tuple[str, str]:
    """Read Account # from Thank You / post-finalize page before leaving for loans list."""
    try:
        account = loan_id_from_url(driver.current_url or "")
        if account and re.fullmatch(r"\d+", account):
            if log:
                log(f"Captured Loan ID from Thank You URL: {account}")
            return account, "loan_id from thank_you_page"

        for span in driver.find_elements(By.CSS_SELECTOR, "div.acc_div span"):
            text = str(span.text or "").strip()
            if re.fullmatch(r"\d+", text):
                if log:
                    log(f"Captured Loan ID from Thank You Account #: {text}")
                return text, "loan_id from thank_you_page"

        seen: set[str] = set()
        for link in driver.find_elements(By.CSS_SELECTOR, "a[href*='/loans/']"):
            href = str(link.get_attribute("href") or "")
            account = loan_id_from_url(href)
            if account and account not in seen:
                seen.add(account)
                if log:
                    log(f"Captured Loan ID from Thank You link: {account}")
                return account, "loan_id from thank_you_page"
    except Exception as exc:
        if log:
            log(f"Thank You Loan ID scrape issue: {exc}")
    return "", ""


def sort_loan_rows_newest_first(rows: list[dict]) -> list[dict]:
    """Prefer highest numeric account numbers first (newest PrivateCompany2 loans)."""

    def _key(row: dict) -> int:
        acct = str(row.get("account_number") or "").strip()
        return int(acct) if acct.isdigit() else -1

    return sorted(rows, key=_key, reverse=True)


def _newest_account_number(rows: list[dict]) -> str:
    ordered = sort_loan_rows_newest_first(rows)
    if not ordered:
        return ""
    return str(ordered[0].get("account_number") or "").strip()


def _append_capture_diag(
    note: str,
    *,
    thank_you_reached: bool,
    list_rows: int,
    pages: int,
    newest: str,
) -> str:
    diag = (
        f"capture_diag: thank_you={'yes' if thank_you_reached else 'no'}, "
        f"list_rows={list_rows}, pages={pages}, newest={newest or 'none'}"
    )
    base = str(note or "").strip()
    return f"{base}; {diag}" if base else diag


def wait_for_thank_you_or_loan_url(
    driver,
    timeout: float = THANK_YOU_WAIT_SEC,
    log=None,
) -> bool:
    """Wait for Thank You h1 or /loans/{id} URL after finalize (Auto + Home)."""

    def _ready(_driver) -> bool:
        if loan_id_from_url(_driver.current_url or ""):
            return True
        for el in _driver.find_elements(
            By.XPATH, "//h1[contains(normalize-space(),'Thank you!')]"
        ):
            if el.is_displayed():
                return True
        return False

    try:
        WebDriverWait(driver, timeout).until(_ready)
        if log:
            log("Thank You / loan URL ready for capture.")
        return True
    except TimeoutException:
        if log:
            log("Thank You page not detected within timeout (continuing to loans list).")
        return False


def _click_loans_list_next_page(driver, log=None) -> bool:
    """Advance dealer loans list pagination when a Next control exists."""
    selectors = (
        "a.next_page",
        "a[rel='next']",
        ".pagination a.next",
        ".pagination .next a",
        "ul.pagination li.next a",
        ".pagination-next a",
    )
    for selector in selectors:
        try:
            for link in driver.find_elements(By.CSS_SELECTOR, selector):
                if link.is_displayed() and link.is_enabled():
                    link.click()
                    _pause(1.5)
                    if log:
                        log(f"Loans list pagination → next page ({selector})")
                    return True
        except Exception:
            continue
    try:
        for link in driver.find_elements(
            By.XPATH,
            "//a[contains(translate(normalize-space(), 'NEXT', 'next'), 'next')]",
        ):
            if link.is_displayed() and link.is_enabled():
                link.click()
                _pause(1.5)
                if log:
                    log("Loans list pagination → Next link")
                return True
    except Exception:
        pass
    return False


def collect_loans_list_rows(
    driver, log=None, *, max_pages: int = MAX_LOANS_LIST_PAGES
) -> tuple[list[dict], int]:
    """Parse current loans list page(s); dedupe by account number."""
    all_rows: list[dict] = []
    seen_accounts: set[str] = set()
    pages_scanned = 0
    for _ in range(max(1, int(max_pages))):
        pages_scanned += 1
        for row in parse_loans_list_rows(driver):
            acct = str(row.get("account_number") or "").strip()
            if not acct or acct in seen_accounts:
                continue
            seen_accounts.add(acct)
            all_rows.append(row)
        if not _click_loans_list_next_page(driver, log=log):
            break
    return all_rows, pages_scanned


def capture_loan_id(
    driver,
    csv_row: dict,
    row_mode: str,
    log=None,
    *,
    thank_you_reached: bool = False,
    claimed_ids: LoanIdClaimTracker | None = None,
    dealer_slug: str = "",
    loan_id_watermark: str = "",
) -> tuple[str, str]:
    """Capture Loan ID: thank-you/loan URL first, then search-first loans list."""
    _t1 = time.monotonic()
    ty_account, ty_note = capture_loan_id_from_thank_you_page(driver, log=log)
    ty_scraped = bool(ty_account)
    if log:
        log(
            f"loan_capture_step 1 thank_you: {'HIT ' + ty_account if ty_account else 'MISS no loan id on page'} "
            f"({time.monotonic() - _t1:.1f}s)"
        )
    if ty_account:
        mode = str(row_mode or "").strip().lower()
        accepted = False
        accept_note = ty_note
        if mode == "auto" and csv_vin(csv_row):
            page_row = {
                "account_number": ty_account,
                "loan_href": loan_detail_url(ty_account, dealer_slug),
            }
            if _verify_vin_on_loan_detail(driver, csv_row, page_row, log=log):
                accepted = True
                accept_note = f"{ty_note}; thank_you_vin_verified"
            elif log:
                log(f"Thank You loan {ty_account} failed VIN verify — continuing to loans list")
        elif mode == "home":
            if _verify_home_loan_account(driver, csv_row, ty_account, log=log):
                accepted = True
                accept_note = f"{ty_note}; thank_you_home_verified"
            else:
                if log:
                    log(
                        f"Thank You loan {ty_account} failed Home verify — continuing to loans list"
                    )
                accept_note = "loan_match_reason: thank_you_home_verify_failed"
        else:
            accepted = True
        if accepted:
            if claimed_ids is not None:
                claimed_ids.claim(ty_account)
            return ty_account, accept_note

    account, note, _rows, _pages = capture_loan_id_from_loans_list(
        driver,
        csv_row,
        row_mode,
        log=log,
        claimed_ids=claimed_ids,
        dealer_slug=dealer_slug,
        loan_id_watermark=loan_id_watermark,
    )
    if account:
        if claimed_ids is not None:
            claimed_ids.claim(account)
        return account, note
    return "", _append_capture_diag(
        note,
        thank_you_reached=bool(thank_you_reached or ty_scraped),
        list_rows=len(_rows),
        pages=_pages,
        newest=_newest_account_number(_rows),
    )


def fold_ascii_name(text: str) -> str:
    """Strip accents so Muñoz matches Munoz on the loans list and in search."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_person_name(text: str) -> str:
    folded = fold_ascii_name(text)
    return re.sub(r"\s+", " ", folded.strip().lower())


def parse_money(text) -> float | None:
    raw = re.sub(r"[^\d.]", "", str(text or ""))
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def parse_term_months(text) -> int | None:
    """Months from CSV Term or loans-list term cell (QoL-N33: PC2 PCOA labels on Store 3)."""
    return parse_privatecompany2_term_months(str(text or ""))


NAME_TITLE_TOKENS = frozenset({"mr", "mrs", "ms", "miss", "dr", "mx"})


def loose_name_tokens(text: str) -> list[str]:
    """8.16.17: letters-only name tokens; '/' and '&' split, punctuation dropped, leading titles removed.
    'Mr. JUANA TINOCO' -> ['juana', 'tinoco']; 'Judith/James Quinn' -> ['judith', 'james', 'quinn']."""
    folded = fold_ascii_name(text).lower().replace("/", " ").replace("&", " ")
    tokens = [re.sub(r"[^a-z]", "", t) for t in folded.split()]
    tokens = [t for t in tokens if t]
    while tokens and tokens[0] in NAME_TITLE_TOKENS:
        tokens = tokens[1:]
    return tokens


def compact_person_name(text: str) -> str:
    """'JudithJames Quinn' and 'Judith/James Quinn' both -> 'judithjamesquinn'."""
    return "".join(loose_name_tokens(text))


def page_name_matches_variants(page_name: str, name_variants: list[str]) -> bool:
    """True when loans-list name matches any CSV-derived variant (slash/co-owner tolerant).
    8.16.17: also matches after normalization, because PrivateCompany2 drops '/' from co-owner names
    ('JudithJames Quinn') and sometimes prefixes a title ('Mr. JUANA TINOCO')."""
    pn = normalize_person_name(page_name)
    if not pn:
        return False
    if pn in name_variants:
        return True
    page_parts = pn.split()
    if len(page_parts) >= 2:
        page_last = page_parts[-1]
        page_first = page_parts[0]
        for variant in name_variants:
            parts = variant.split()
            if len(parts) < 2 or parts[-1] != page_last:
                continue
            if parts[0] == page_first:
                return True
    loose = loose_name_tokens(page_name)
    if len(loose) < 2:
        return False
    page_compact = "".join(loose)
    for variant in name_variants:
        vt = loose_name_tokens(variant)
        if len(vt) < 2:
            continue
        if "".join(vt) == page_compact:
            return True
        if vt[0] == loose[0] and vt[-1] == loose[-1]:
            return True
    return False


def _slash_name_parts(raw: str) -> list[str]:
    s = str(raw or "").strip()
    if not s:
        return []
    if "/" not in s:
        return [s]
    parts = [p.strip() for p in s.split("/") if p.strip()]
    return parts or [s]


def csv_customer_name_variants(row: dict) -> list[str]:
    """Normalized full names to match PrivateCompany2 loans list (handles / and & in first or last)."""
    raw_first = str(row_get_ci(row, "Customer First Name", "First Name") or "").strip()
    raw_last = str(row_get_ci(row, "Customer Last Name", "Last Name") or "").strip()
    variants: list[str] = []

    def _add(first_part: str, last_part: str) -> None:
        first_part = normalize_customer_first_name(first_part)
        full = normalize_person_name(f"{first_part} {last_part}".strip())
        if full and full not in variants:
            variants.append(full)

    if "&" in raw_first:
        raw_first = raw_first.split("&", 1)[0].strip()

    firsts = _slash_name_parts(raw_first) or ([raw_first] if raw_first else [])
    lasts = _slash_name_parts(raw_last) or ([raw_last] if raw_last else [""])
    _add(raw_first, raw_last)
    for first_part in firsts:
        for last_part in lasts:
            _add(first_part, last_part)
    if len(firsts) >= 2:
        combined_first = f"{firsts[0]} {firsts[1]}"
        for last_part in lasts:
            _add(combined_first, last_part)
    return variants


def csv_customer_name(row: dict) -> str:
    variants = csv_customer_name_variants(row)
    return variants[0] if variants else ""


def csv_home_match_tokens(row: dict) -> tuple[str, str, str]:
    policy = re.sub(
        r"\s+",
        "",
        str(row_get_ci(row, "Policy Number", "policy_number") or "").strip().upper(),
    )
    address = normalize_person_name(str(row_get_ci(row, "Address", "address_1", "address") or ""))
    zip_code = re.sub(r"\D", "", str(row_get_ci(row, "Customer Zip Code", "Zip", "zip") or ""))[:5]
    return policy, address, zip_code


def pick_newest_loan_row(rows: list[dict]) -> dict | None:
    ordered = sort_loan_rows_newest_first(rows)
    return ordered[0] if ordered else None


def csv_cost_amount(row: dict) -> float | None:
    return parse_money(row_get_ci(row, "Cost", "cost"))


def term_matches(csv_term: int | None, page_term: int | None, row_mode: str) -> bool:
    if csv_term is None or page_term is None:
        return False
    if csv_term == page_term:
        return True
    if str(row_mode or "").strip().lower() == "home" and csv_term == 36 and page_term == 35:
        return True
    return False


def _loan_list_term_matches_row(
    csv_row: dict,
    page_row: dict,
    row_mode: str,
    *,
    dealer_slug: str = "",
) -> bool:
    """Term gate for loans-list matching (Store 3 list shows ``35 mo`` vs CSV 48)."""
    csv_term = parse_term_months(row_get_ci(csv_row, "Term", "term"))
    page_term = page_row.get("term_months")
    term_raw = str(page_row.get("term_raw") or "").strip()
    if term_matches(csv_term, page_term, row_mode):
        return True
    slug = (dealer_slug or resolve_dealer_slug()).strip()
    if slug == STORE3_DEALER_SLUG and str(row_mode or "").strip().lower() == "auto":
        if store3_auto_list_term_matches(csv_term, page_term, term_raw=term_raw):
            return True
    if str(row_mode or "").strip().lower() != "auto" or csv_term is None:
        return False
    if not term_raw:
        return False
    prot = str(row_get_ci(csv_row, "Protection", "Protections") or "").strip()
    if not prot:
        return False
    mapped = (protection_to_pc2_pcoa_label().get(prot) or "").strip()
    if mapped and mapped.lower() == term_raw.lower():
        from store3_term_options import pc2_pcoa_months_by_label

        return pc2_pcoa_months_by_label().get(mapped) == csv_term
    return False


def amount_matches_soft(csv_amount: float | None, page_amount: float | None) -> bool:
    if csv_amount is None or page_amount is None:
        return True
    if csv_amount <= 0 or page_amount <= 0:
        return True
    diff = abs(page_amount - csv_amount)
    if diff <= LOAN_AMOUNT_TOLERANCE_ABS:
        return True
    denom = max(csv_amount, page_amount)
    return bool(denom and (diff / denom) <= LOAN_AMOUNT_TOLERANCE_PCT)


def parse_loans_list_rows(driver, *, with_status: bool = False) -> list[dict]:
    """Rows on the current loans list page. ``with_status`` (8.16.18 pre-check only) also reads the
    status line under the customer name (e.g. "Pending funding") into ``status``."""
    rows: list[dict] = []
    for tr in driver.find_elements(By.CSS_SELECTOR, "tr.row.row-before-notes"):
        try:
            name_el = tr.find_element(By.CSS_SELECTOR, "td.name h4 a")
            name = str(name_el.text or "").strip()
            href = str(name_el.get_attribute("href") or "")
            account = str(tr.find_element(By.CSS_SELECTOR, "div.acc_div span").text or "").strip()
            if not account or not re.fullmatch(r"\d+", account):
                continue
            url_id = loan_id_from_url(href)
            if url_id and url_id != account:
                account = url_id
            amount_text = ""
            term_text = ""
            try:
                amount_text = tr.find_element(By.CSS_SELECTOR, "td.amount span.value").text
            except Exception:
                pass
            try:
                term_text = tr.find_element(By.CSS_SELECTOR, "td.term span.value").text
            except Exception:
                pass
            term_raw = str(term_text or "").strip()
            demo_els = tr.find_elements(By.CSS_SELECTOR, "span.demo")
            is_home = any(str(el.text or "").strip().upper() == "HW" for el in demo_els)
            rows.append(
                {
                    "name": name,
                    "account_number": account,
                    "amount": parse_money(amount_text),
                    "term_raw": term_raw,
                    "term_months": parse_term_months(term_raw),
                    "is_home": is_home,
                    "loan_href": href,
                }
            )
            if with_status:
                rows[-1]["status"] = _loans_list_row_status(tr)
                rows[-1]["created"] = _loans_list_row_created(tr)
        except Exception:
            continue
    return rows


def privatecompany2_status_from_text(text) -> str:
    """8.16.18: map a loans-list status line ("Pending funding", "Booked", ...) to the PrivateCompany2 status
    name. Only whole lines count, so "Late fee" or a plan name never reads as a status."""
    for raw_line in str(text or "").splitlines():
        line = re.sub(r"[^a-z]+", " ", raw_line.lower()).strip()
        if line in PRIVATECOMPANY2_STATUS_LABELS:
            return PRIVATECOMPANY2_STATUS_LABELS[line]
    return ""


LOANS_LIST_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")


def loans_list_created_date(text):
    """8.16.18: creation date on a loans-list row ("09/24/26 07:32 PM" under the account #)."""
    m = LOANS_LIST_DATE_RE.search(str(text or ""))
    if not m:
        return None
    month, day, year = (int(x) for x in m.groups())
    if year < 100:
        year += 2000
    try:
        return datetime(year, month, day).date()
    except ValueError:
        return None


def _loans_list_row_created(tr):
    try:
        return loans_list_created_date(tr.find_element(By.CSS_SELECTOR, "td.name").text)
    except Exception:
        return None


def _loans_list_row_status(tr) -> str:
    try:
        status = privatecompany2_status_from_text(tr.find_element(By.CSS_SELECTOR, "td.name").text)
        if status:
            return status
    except Exception:
        pass
    try:
        return privatecompany2_status_from_text(tr.text)
    except Exception:
        return ""


def filter_loan_rows_by_name(
    csv_row: dict,
    page_rows: list[dict],
    row_mode: str,
    *,
    require_type: bool = True,
) -> list[dict]:
    """Name + Auto/Home only (Store 2 VIN fallback when list term column disagrees with CSV)."""
    name_variants = csv_customer_name_variants(csv_row)
    expect_home = str(row_mode or "").strip().lower() == "home"
    if not name_variants:
        return []
    out: list[dict] = []
    for page_row in page_rows:
        if not page_name_matches_variants(str(page_row.get("name", "")), name_variants):
            continue
        if require_type and bool(page_row.get("is_home")) != expect_home:
            continue
        out.append(page_row)
    return out


def filter_loan_rows_by_term_type(
    csv_row: dict,
    page_rows: list[dict],
    row_mode: str,
    *,
    dealer_slug: str = "",
) -> list[dict]:
    expect_home = str(row_mode or "").strip().lower() == "home"
    out: list[dict] = []
    for page_row in page_rows:
        if not _loan_list_term_matches_row(
            csv_row, page_row, row_mode, dealer_slug=dealer_slug
        ):
            continue
        if bool(page_row.get("is_home")) != expect_home:
            continue
        out.append(page_row)
    return out


def _auto_vin_scan_candidates(
    csv_row: dict,
    page_rows: list[dict],
    row_mode: str,
    *,
    dealer_slug: str = "",
    matched_rows: list[dict] | None = None,
    no_name_match: bool = False,
) -> list[dict]:
    """Name matches only. Term-only rows are not opened."""
    del dealer_slug, no_name_match
    if matched_rows:
        return list(matched_rows)
    return sort_loan_rows_newest_first(
        filter_loan_rows_by_name(csv_row, page_rows, row_mode)
    )


class LoanIdentityScan:
    """Detail pages already opened for this row, plus older-loan notes."""

    def __init__(self, watermark: str = ""):
        self.watermark = str(watermark or "").strip()
        self.checked: set[str] = set()
        self.duplicate_notes: list[str] = []
        self.full_list_checked = False
        self.searched = False
        self.search_used = False
        self.rejected: dict[str, str] = {}

    def reject(self, account: str, why: str) -> None:
        account = str(account or "").strip()
        if account and why and account not in self.rejected:
            self.rejected[account] = why

    def add_duplicate(self, kind: str, account: str) -> None:
        note = f"{kind}: existing loan {account}"
        if note not in self.duplicate_notes:
            self.duplicate_notes.append(note)


def account_is_newer_than_watermark(account: str, watermark: str) -> bool:
    """True when this account was created after the pre-payment list snapshot."""
    account = str(account or "").strip()
    watermark = str(watermark or "").strip()
    if not account.isdigit():
        return False
    if not watermark.isdigit():
        return True
    return int(account) > int(watermark)


def loan_list_gap_note(
    csv_row: dict,
    page_row: dict,
    row_mode: str,
    *,
    dealer_slug: str = "",
) -> str:
    """Month or amount disagreement to store in notes after identity confirms."""
    parts: list[str] = []
    csv_term = parse_term_months(row_get_ci(csv_row, "Term", "term"))
    page_term = page_row.get("term_months")
    if (
        csv_term is not None
        and page_term is not None
        and not _loan_list_term_matches_row(
            csv_row, page_row, row_mode, dealer_slug=dealer_slug
        )
    ):
        parts.append(f"term_mismatch: list {page_term} mo vs sheet {csv_term}")
    csv_amount = csv_cost_amount(csv_row)
    page_amt = page_row.get("amount")
    if (
        csv_amount is not None
        and page_amt is not None
        and not amount_matches_soft(csv_amount, page_amt)
    ):
        parts.append(
            f"amount_mismatch: CSV {csv_amount:.2f} vs list {float(page_amt):.2f}"
        )
    return "; ".join(parts)


def snapshot_newest_loan_account(driver, dealer_slug: str = "", log=None) -> str:
    """Newest Account # already on the loans list, before this quote is paid."""
    url = dealer_loans_list_url(dealer_slug)
    safe_get(driver, url, log=log, wait_ready=False)
    _pause(1.0)
    newest = _newest_account_number(parse_loans_list_rows(driver))
    if log:
        log(f"Loan ID watermark (newest before this quote): {newest or 'none'}")
    return newest


def loans_list_search_url(term: str, dealer_slug: str = "") -> str:
    """PrivateCompany2 loans list 'Search All' (loan #, customer name, VIN) as a GET URL."""
    from urllib.parse import urlencode

    return dealer_loans_list_url(dealer_slug) + "?" + urlencode({"search": str(term or "").strip()})


def _find_loans_search_box(driver):
    """8.16.17: target PrivateCompany2's Search All box (#search) only; never the date-range filters."""
    for el in driver.find_elements(By.CSS_SELECTOR, "input#search, input[name='search']"):
        try:
            if el.is_displayed():
                return el
        except Exception:
            continue
    for el in driver.find_elements(By.CSS_SELECTOR, "input"):
        try:
            if not el.is_displayed():
                continue
        except Exception:
            continue
        blob = " ".join(
            [
                el.get_attribute("id") or "",
                el.get_attribute("name") or "",
                el.get_attribute("placeholder") or "",
                el.get_attribute("type") or "",
                el.get_attribute("class") or "",
            ]
        ).lower()
        if "date" in blob or (el.get_attribute("readonly") is not None):
            continue
        if any(token in blob for token in ("search", "query", "filter", "customer", "name")):
            return el
    return None


def search_loans_list_by_last_name(
    driver, csv_row: dict, log=None, *, query: str = "", dealer_slug: str = ""
) -> list[dict]:
    """Search the loans list by last name (or ``query``) and return the rows that come back."""
    last = str(row_get_ci(csv_row, "Customer Last Name", "Last Name") or "").strip()
    raw_query = str(query or last).strip()
    if not query and "/" in last:
        raw_query = last.split("/", 1)[0].strip() or last
    term = fold_ascii_name(raw_query).strip() or raw_query
    if not term:
        return []
    if log:
        log(f"Loans list search: {term}")
    try:
        # 8.16.17: typing + Enter in #search never submitted the form (list stayed unfiltered).
        safe_get(driver, loans_list_search_url(term, dealer_slug), log=log, wait_ready=False)
        _pause(1.0)
    except Exception as exc:
        if log:
            log(f"Loans search issue: {exc}")
        return []
    if "search=" not in str(getattr(driver, "current_url", "") or ""):
        if log:
            log("Loans search not applied (URL has no search=) — treating as no result")
        return []
    return parse_loans_list_rows(driver)


def search_loans_list_by_vin(driver, csv_row: dict, log=None, *, dealer_slug: str = "") -> list[dict]:
    """8.16.17 step 2: PrivateCompany2 Search All matches VIN exactly; returns the list rows for that VIN."""
    vin = csv_vin(csv_row)
    if len(vin) < 11:
        return []
    return search_loans_list_by_last_name(
        driver, csv_row, log=log, query=vin, dealer_slug=dealer_slug
    )


def pick_vin_search_row(
    rows: list[dict], watermark: str, claimed_ids=None
) -> tuple[str, str]:
    """Accept only one Auto loan, newer than this quote's watermark, not claimed by another row.
    Returns (account, reason) — reason is vin_search_exact / vin_search_none /
    vin_search_existing_only / ambiguous_vin_<n>."""
    auto_rows = [r for r in rows if not r.get("is_home")]
    if not auto_rows:
        return "", "vin_search_none"
    fresh = []
    for r in sort_loan_rows_newest_first(auto_rows):
        acct = str(r.get("account_number") or "").strip()
        if not acct.isdigit():
            continue
        if str(watermark or "").strip().isdigit() and not account_is_newer_than_watermark(acct, watermark):
            continue
        if claimed_ids is not None and claimed_ids.contains(acct):
            continue
        fresh.append(acct)
    if len(fresh) == 1:
        return fresh[0], "vin_search_exact"
    if not fresh:
        return "", "vin_search_existing_only"
    return "", f"ambiguous_vin_{len(fresh)}"


def match_loan_by_vin_detail_pages(
    driver,
    csv_row: dict,
    candidates: list[dict],
    log=None,
) -> tuple[str, str]:
    """Visit loan detail pages and match CSV VIN in page content (Auto disambiguation)."""
    target_vin = csv_vin(csv_row)
    if not target_vin or len(target_vin) < 11:
        return "", ""
    ordered = sort_loan_rows_newest_first(candidates)
    for page_row in ordered[:MAX_VIN_DETAIL_LOOKUPS]:
        href = str(page_row.get("loan_href") or "").strip()
        account = str(page_row.get("account_number") or "").strip()
        if not href and account:
            href = loan_detail_url(account)
        if not href:
            continue
        try:
            safe_get(driver, href, log=log, wait_ready=False)
            _pause(1.2)
            page_text = re.sub(r"\s+", "", (driver.page_source or "").upper())
            if target_vin not in page_text:
                continue
            acc = account or loan_id_from_url(href)
            if acc and log:
                log(f"Captured Loan ID via VIN on detail page: {acc}")
            return acc, "loan_id from vin_detail_page"
        except Exception as exc:
            if log:
                log(f"VIN detail lookup issue ({href}): {exc}")
    return "", "loan_match_reason: vin_not_found"


VIN_FALLBACK_MAX_LOOKUPS = 25


def vin_fallback_window_candidates(
    csv_row: dict,
    list_rows: list[dict],
    watermark: str,
    claimed_ids: LoanIdClaimTracker | None = None,
) -> list[dict]:
    """Post-run VIN fallback candidates (10/29): Auto loans created after the run watermark that
    no other row has claimed, newest first. Empty when there is no watermark or no usable VIN, so
    an older loan on the same vehicle can never be picked up."""
    if not str(watermark or "").strip().isdigit():
        return []
    if len(csv_vin(csv_row)) < 11:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for page_row in sort_loan_rows_newest_first(list_rows):
        acct = str(page_row.get("account_number") or "").strip()
        if not acct.isdigit() or acct in seen:
            continue
        seen.add(acct)
        if page_row.get("is_home"):
            continue
        if not account_is_newer_than_watermark(acct, watermark):
            continue
        if claimed_ids is not None and claimed_ids.contains(acct):
            continue
        out.append(page_row)
    return out[:VIN_FALLBACK_MAX_LOOKUPS]


def find_loan_by_vin_in_window(
    driver,
    csv_row: dict,
    candidates: list[dict],
    *,
    dealer_slug: str = "",
    log=None,
) -> tuple[str, str]:
    """Open each candidate's own loan page; accept the first whose page shows the CSV VIN.
    Confirms the browser is really on that loan (URL has /loans/<id>) before reading the page, so
    a VIN left on a previous page can never be credited to the wrong account."""
    target_vin = csv_vin(csv_row)
    if len(target_vin) < 11:
        return "", ""
    for page_row in candidates:
        acct = str(page_row.get("account_number") or "").strip()
        href = loan_detail_url(acct, dealer_slug)
        if not href:
            continue
        try:
            safe_get(driver, href, log=log, wait_ready=False)
            _pause(1.2)
            if f"/loans/{acct}" not in str(getattr(driver, "current_url", "") or ""):
                continue
            page_text = re.sub(r"\s+", "", (driver.page_source or "").upper())
            if target_vin in page_text:
                listed = str(page_row.get("name") or "").strip()
                if log:
                    log(f"VIN fallback: loan {acct} has this VIN (list name {listed!r})")
                return acct, f"loan_match_reason: vin_fallback_window; list name {listed!r}"
        except Exception as exc:
            if log:
                log(f"VIN fallback lookup issue ({acct}): {exc}")
    return "", ""


def precheck_already_converted_enabled() -> bool:
    """8.16.18: on by default; turn off with [PRECHECK] already_converted = no in config.txt."""
    try:
        cfg_path = find_config_path()
        if not cfg_path:
            return True
        cfg = ConfigParser()
        cfg.read(cfg_path)
        if cfg.has_section("PRECHECK") and cfg.has_option("PRECHECK", "already_converted"):
            val = cfg.get("PRECHECK", "already_converted").strip().lower()
            return val in ("yes", "true", "1", "on")
    except Exception:
        pass
    return True


def _precheck_search_rows(driver, term: str, dealer_slug: str = "", log=None) -> list[dict]:
    """PrivateCompany2 Search All (GET URL) for ``term``; list rows with their status line."""
    term = str(term or "").strip()
    if not term:
        return []
    safe_get(driver, loans_list_search_url(term, dealer_slug), log=log, wait_ready=False)
    _pause(1.0)
    if "search=" not in str(getattr(driver, "current_url", "") or ""):
        if log:
            log("Pre-check: loans search not applied (URL has no search=)")
        return []
    return parse_loans_list_rows(driver, with_status=True)


def _precheck_detail_text(driver, account: str, dealer_slug: str = "", log=None) -> str:
    """Page text of one loan's own page (upper-case, no spaces); '' if the browser is not on it."""
    href = loan_detail_url(account, dealer_slug)
    if not href:
        return ""
    safe_get(driver, href, log=log, wait_ready=False)
    _pause(1.2)
    if f"/loans/{account}" not in str(getattr(driver, "current_url", "") or ""):
        return ""
    return re.sub(r"\s+", "", (driver.page_source or "").upper())


def _precheck_policy_tokens(csv_row: dict) -> list[str]:
    """Full policy # (and without the PRIV prefix). Shorter cores are too loose to prove identity."""
    policy = re.sub(r"\s+", "", str(row_get_ci(csv_row, "Policy Number", "policy_number") or "").upper())
    if len(policy) < 6:
        return []
    tokens = [policy]
    if policy.startswith("PRIV") and len(policy) > 8:
        tokens.append(policy[2:])
    return tokens


def find_active_loan_for_quote(
    driver,
    csv_row: dict,
    row_mode: str,
    *,
    dealer_slug: str = "",
    log=None,
) -> tuple[str, str, str]:
    """8.16.18 pre-check. Returns (loan_id, status, how) for an ACTIVE PrivateCompany2 loan that is already
    this quote's conversion, or ("", "", "") when none is found.

    Auto: Search All by VIN; the loan page must show the VIN, and the list name must match the
    customer or the loan page must show the policy #. Any mode: Search All by last name; the list
    name and Auto/Home type must match and the loan page must show the policy #. Only statuses in
    ACTIVE_PRIVATECOMPANY2_LOAN_STATUSES count; paid / cancelled / unknown status never skips a quote. The
    loan must also be created on/after the row's Effective Date, so an older loan on the same
    vehicle (an earlier contract, often pending_cancellation) is never taken for this quote."""
    is_home = str(row_mode or "").strip().lower() == "home"
    name_variants = csv_customer_name_variants(csv_row)
    policy_tokens = _precheck_policy_tokens(csv_row)
    vin = csv_vin(csv_row)
    looked: set[str] = set()
    sold_on = precheck_effective_date(csv_row)
    eff_raw = sold_on.strftime("%m/%d/%Y") if sold_on else ""
    if sold_on is None:
        if log:
            log("Pre-check: no Effective Date on this row - cannot tell an old loan from this quote's; not skipping")
        return "", "", ""
    earliest = sold_on - timedelta(days=PRECHECK_CREATED_GRACE_DAYS)

    def _active(rows: list[dict]) -> list[dict]:
        out = []
        for r in sort_loan_rows_newest_first(rows):
            acct = str(r.get("account_number") or "").strip()
            status = str(r.get("status") or "")
            if not acct.isdigit():
                continue
            if status not in PRECHECK_EXISTING_STATUSES:
                if log and status:
                    log(f"Pre-check: loan {acct} is {status} - ignored")
                continue
            created = r.get("created")
            if created is None or created < earliest:
                if log:
                    log(
                        f"Pre-check: loan {acct} ({status}) was created {created or 'on an unknown date'}, "
                        f"before this quote's Effective Date {eff_raw} - another quote's loan, ignored"
                    )
                continue
            out.append(r)
        return out

    if not is_home and len(vin) >= 11:
        rows = [r for r in _precheck_search_rows(driver, vin, dealer_slug, log) if not r.get("is_home")]
        for r in _active(rows)[:PRECHECK_MAX_DETAIL_LOOKUPS]:
            acct = str(r["account_number"])
            looked.add(acct)
            page = _precheck_detail_text(driver, acct, dealer_slug, log)
            if not page or vin not in page:
                continue
            listed = str(r.get("name") or "")
            if name_variants and page_name_matches_variants(listed, name_variants):
                return acct, str(r["status"]), f"VIN + name match on loan {acct} ({listed})"
            if any(t in page for t in policy_tokens):
                return acct, str(r["status"]), f"VIN + policy # match on loan {acct} ({listed})"
            if log:
                log(
                    f"Pre-check: active loan {acct} has this VIN but name {listed!r} and policy # "
                    "do not match - not skipping"
                )

    if policy_tokens and name_variants:
        last = str(row_get_ci(csv_row, "Customer Last Name", "Last Name") or "").strip()
        if "/" in last:
            last = last.split("/", 1)[0].strip() or last
        term = fold_ascii_name(last).strip() or last
        if term:
            rows = _precheck_search_rows(driver, term, dealer_slug, log)
            rows = [
                r
                for r in rows
                if bool(r.get("is_home")) == is_home
                and page_name_matches_variants(str(r.get("name") or ""), name_variants)
            ]
            for r in _active(rows):
                acct = str(r["account_number"])
                if acct in looked:
                    continue
                if len(looked) >= PRECHECK_MAX_DETAIL_LOOKUPS * 2:
                    break
                looked.add(acct)
                page = _precheck_detail_text(driver, acct, dealer_slug, log)
                if page and any(t in page for t in policy_tokens):
                    listed = str(r.get("name") or "")
                    return acct, str(r["status"]), f"name + policy # match on loan {acct} ({listed})"
    return "", "", ""


def format_already_converted_message(loan_id: str, status: str) -> str:
    kind = "active" if status in ACTIVE_PRIVATECOMPANY2_LOAN_STATUSES else "existing"
    return f"already converted - {kind} PrivateCompany2 loan {loan_id} ({status})"


def precheck_effective_date(csv_row: dict):
    """Row Effective Date as a date; accepts mm/dd/yyyy, yyyy-mm-dd and Excel serials (46300)."""
    raw = str(row_get_ci(csv_row, "Effective Date", "effective_date") or "").strip()
    if raw.endswith(".0"):
        raw = raw[:-2]
    if raw.isdigit() and 30000 < int(raw) < 80000:
        return (datetime(1899, 12, 30) + timedelta(days=int(raw))).date()
    norm = normalize_effective_date_mmddyyyy(raw.split(" ")[0] if raw else raw)
    if not norm:
        return None
    try:
        return datetime.strptime(norm, "%m/%d/%Y").date()
    except ValueError:
        return None


def find_active_loan_on_vin(driver, csv_row: dict, *, dealer_slug: str = "", log=None):
    """8.16.18 plan-unavailable follow-up: newest ACTIVE Auto loan whose page shows this VIN, any
    creation date and any name. Returns (loan_id, status, created) or ("", "", None)."""
    vin = csv_vin(csv_row)
    if len(vin) < 11:
        return "", "", None
    rows = [r for r in _precheck_search_rows(driver, vin, dealer_slug, log) if not r.get("is_home")]
    rows = [r for r in sort_loan_rows_newest_first(rows) if str(r.get("status") or "") in ACTIVE_PRIVATECOMPANY2_LOAN_STATUSES]
    for r in rows[:PRECHECK_MAX_DETAIL_LOOKUPS]:
        acct = str(r.get("account_number") or "")
        page = _precheck_detail_text(driver, acct, dealer_slug, log)
        if page and vin in page:
            return acct, str(r.get("status") or ""), r.get("created")
    return "", "", None


def _verify_vin_on_loan_detail(
    driver,
    csv_row: dict,
    page_row: dict,
    log=None,
) -> bool:
    """Open one loan detail page and confirm CSV VIN appears in page source."""
    target_vin = csv_vin(csv_row)
    if not target_vin or len(target_vin) < 11:
        return False
    href = str(page_row.get("loan_href") or "").strip()
    account = str(page_row.get("account_number") or "").strip()
    if not href and account:
        href = loan_detail_url(account)
    if not href:
        return False
    try:
        safe_get(driver, href, log=log, wait_ready=False)
        _pause(1.2)
        page_text = re.sub(r"\s+", "", (driver.page_source or "").upper())
        if target_vin in page_text:
            if log:
                acc = account or loan_id_from_url(href)
                log(f"VIN verified on loan detail page: {acc}")
            return True
    except Exception as exc:
        if log:
            log(f"VIN verify issue ({href}): {exc}")
    return False


def _accept_auto_name_match_with_vin_verify(
    driver,
    csv_row: dict,
    row_mode: str,
    account: str,
    note: str,
    reason: str,
    matched_rows: list[dict],
    page_rows: list[dict],
    log=None,
    *,
    dealer_slug: str = "",
) -> tuple[str, str, str]:
    """
    Auto name/term matches must pass VIN on the detail page before accept.
    Other name hits are opened once by confirm_unchecked_name_loans.
    """
    del page_rows, dealer_slug
    is_auto = str(row_mode or "").strip().lower() == "auto"
    has_vin = bool(csv_vin(csv_row))
    if not is_auto or not has_vin or reason not in (
        "name_term_match",
        "name_term_amount_match",
        "name_match_soft_term",
        "name_match_soft_amount",
        "amount_mismatch",
    ):
        return account, note, reason

    matched = matched_rows[0] if matched_rows else None
    if matched and _verify_vin_on_loan_detail(driver, csv_row, matched, log=log):
        return account, "loan_match_reason: name_term_vin_verified", "name_term_vin_verified"

    if log:
        log(f"Name/term match {account} failed VIN verify")
    return "", "loan_match_reason: name_term_vin_failed", "name_term_vin_failed"


def _home_verify_email(csv_row: dict) -> str:
    """Email PrivateCompany2 stored on the loan — fallback used at convert, else CSV Email."""
    used = str(row_get_ci(csv_row, "email_used", "Email Used") or "").strip().lower()
    csv_email = str(row_get_ci(csv_row, "Email") or "").strip().lower()
    return used or csv_email


def _home_has_verify_tokens(csv_row: dict) -> bool:
    """Home loan ID must not be accepted without at least one identity token to verify."""
    policy, address, zip_code = csv_home_match_tokens(csv_row)
    email = _home_verify_email(csv_row)
    street_num = re.match(r"^(\d+)", address.strip())
    return bool(
        policy
        or (zip_code and street_num)
        or email
    )


def _verify_home_loan_account(
    driver,
    csv_row: dict,
    account: str,
    log=None,
) -> bool:
    """Verify a candidate Home loan ID on its detail page."""
    account = str(account or "").strip()
    if not account or not _home_has_verify_tokens(csv_row):
        return False
    page_row = {
        "account_number": account,
        "loan_href": loan_detail_url(account),
    }
    return _verify_home_on_loan_detail(driver, csv_row, page_row, log=log)


def _home_policy_token_variants(policy: str) -> list[str]:
    policy = re.sub(r"\s+", "", str(policy or "").strip().upper())
    if not policy:
        return []
    tokens = [policy]
    if policy.startswith("PRIV") and len(policy) > 4:
        tokens.append(policy[2:])
    core = re.sub(r"^PRIV[A-Z]+", "", policy)
    if core and core not in tokens:
        tokens.append(core)
    return tokens


def csv_protection_name(row: dict) -> str:
    return cell_or_blank(row_get_ci(row, *PROTECTION_HEADERS))


def csv_home_coverage_want(row: dict) -> str:
    """Products-tab label: CSV Protection, else Coverage_DropDown."""
    prot = csv_protection_name(row)
    if prot:
        return prot
    return coverage_dropdown_csv_value(row)


def _norm_product_label(text: str) -> str:
    return re.sub(r"\s+", " ", unescape(str(text or "")).strip().lower())


def _html_div_inners_by_class(html: str, class_name: str) -> list[str]:
    out: list[str] = []
    pattern = re.compile(
        rf'<div\b[^>]*class="[^"]*\b{re.escape(class_name)}\b[^"]*"[^>]*>',
        re.I,
    )
    raw = html or ""
    lower = raw.lower()
    i = 0
    while True:
        m = pattern.search(raw, i)
        if not m:
            break
        inner_start = m.end()
        depth = 1
        pos = inner_start
        inner = None
        while pos < len(raw) and depth:
            nxt_open = lower.find("<div", pos)
            nxt_close = lower.find("</div>", pos)
            if nxt_close < 0:
                break
            if nxt_open >= 0 and nxt_open < nxt_close:
                after = lower[nxt_open + 4 : nxt_open + 5]
                if after in ("", " ", ">", "/", "\n", "\t", "\r"):
                    depth += 1
                pos = nxt_open + 4
                continue
            depth -= 1
            if depth == 0:
                inner = raw[inner_start:nxt_close]
                pos = nxt_close + 6
                break
            pos = nxt_close + 6
        if inner is not None:
            out.append(inner)
            i = pos
        else:
            i = m.end()
    return out


def extract_product_tab_labels(page_raw: str) -> list[str]:
    """Visible product names from PrivateCompany2 Products tab `.description-tooltip`."""
    labels: list[str] = []
    for inner in _html_div_inners_by_class(page_raw or "", "description-tooltip"):
        text = _norm_product_label(re.sub(r"<[^>]+>", " ", inner))
        if text and text not in labels:
            labels.append(text)
    return labels


def _protection_name_matches(csv_name: str, page_label: str) -> bool:
    want = _norm_product_label(csv_name)
    got = _norm_product_label(page_label)
    if not want or not got:
        return False
    if want == got:
        return True
    if want not in got:
        return False
    if re.search(re.escape(want) + r"\s*\+", got) and not want.endswith("+"):
        return False
    for opt in _KNOWN_PROTECTION_LABELS:
        n = _norm_product_label(opt)
        if n != want and n in got and len(n) > len(want) and want in n:
            return False
    return True


def _home_coverage_confirms(
    csv_row: dict,
    page_raw: str,
    extra_labels: list[str] | None = None,
) -> bool:
    """Fail closed on Products-tab mismatch; fail open if CSV or tab label is missing."""
    want = csv_home_coverage_want(csv_row)
    if not want:
        return True
    labels = list(extract_product_tab_labels(page_raw))
    for lab in extra_labels or []:
        text = _norm_product_label(lab)
        if text and text not in labels:
            labels.append(text)
    productish = [
        lab
        for lab in labels
        if "privatecompany" in lab
        or any(
            _norm_product_label(opt) in lab or lab in _norm_product_label(opt)
            for opt in _KNOWN_PROTECTION_LABELS
        )
    ]
    check = productish or labels
    if not check:
        return True
    return any(_protection_name_matches(want, lab) for lab in check)


def _click_products_tab(driver, log=None) -> None:
    try:
        tabs = driver.find_elements(By.CSS_SELECTOR, _PRODUCT_TAB_LINK_SEL)
    except Exception:
        return
    if not tabs:
        return
    try:
        robust_click(driver, tabs[0])
        _pause(0.5)
        if log:
            log("Home verify: opened Products tab")
    except Exception as exc:
        if log:
            log(f"Home verify: Products tab click skipped ({exc})")


def _read_products_tab_labels(driver, page_raw: str) -> list[str]:
    labels = extract_product_tab_labels(page_raw)
    try:
        for el in driver.find_elements(By.CSS_SELECTOR, _PRODUCT_TOOLTIP_SEL):
            text = re.sub(r"\s+", " ", str(getattr(el, "text", "") or "")).strip()
            if text and text not in labels:
                labels.append(text)
    except Exception:
        pass
    return labels


def _load_home_detail_for_verify(driver, href: str, log=None) -> tuple[str, list[str]]:
    """Open loan detail, click Products, return (page_source, product labels)."""
    safe_get(driver, href, log=log, wait_ready=False)
    _pause(1.2)
    _click_products_tab(driver, log=log)
    page_raw = ""
    try:
        page_raw = driver.page_source or ""
    except Exception:
        page_raw = ""
    return page_raw, _read_products_tab_labels(driver, page_raw)


def _page_matches_home_detail(
    csv_row: dict,
    page_raw: str,
    extra_product_labels: list[str] | None = None,
) -> bool:
    """True when loan detail page contains CSV policy, address+zip, or email — plus Products coverage when visible."""
    policy, address, zip_code = csv_home_match_tokens(csv_row)
    policy_tokens = _home_policy_token_variants(policy)
    email = _home_verify_email(csv_row)
    page_compact = re.sub(r"\s+", "", page_raw.upper())
    page_lower = page_raw.lower()
    identity_ok = False
    for tok in policy_tokens:
        if tok in page_compact:
            identity_ok = True
            break
    if not identity_ok:
        street_num_match = re.match(r"^(\d+)", address.strip())
        street_num = street_num_match.group(1) if street_num_match else ""
        if zip_code and zip_code in page_raw and street_num and street_num in page_raw:
            identity_ok = True
    if not identity_ok and email and email in page_lower:
        identity_ok = True
    if not identity_ok:
        return False
    return _home_coverage_confirms(csv_row, page_raw, extra_product_labels)


def _email_aliases(email: str) -> list[str]:
    """8.16.17: PrivateCompany2 sometimes stores the @example.net fallback as @example.com."""
    email = str(email or "").strip().lower()
    if not email:
        return []
    out = [email]
    local, _, domain = email.partition("@")
    if domain == "example.net":
        out.append(f"{local}@example.com")
    elif domain == "example.com":
        out.append(f"{local}@example.net")
    return out


def csv_payment_last4(csv_row: dict) -> str:
    digits = re.sub(r"\D", "", str(row_get_ci(csv_row, "Card Number") or ""))
    if len(digits) < 4:
        digits = re.sub(r"\D", "", str(row_get_ci(csv_row, "Account #", "Account Number") or ""))
    return digits[-4:] if len(digits) >= 4 else ""


def _autopay_last4_matches(csv_row: dict, page_raw: str) -> bool:
    """Loan page 'Auto Pay Method: Debit Card - 5885' / 'Checking Account - 0077' vs CSV last 4."""
    want = csv_payment_last4(csv_row)
    if not want:
        return False
    m = re.search(r'id="auto_pay_method"[^>]*>[^<]*?(\d{4})\s*<', page_raw) or re.search(r"Auto Pay Method:\s*\n?\s*[^\n<]*?-\s*(\d{4})", page_raw)
    return bool(m and m.group(1) == want)


def _page_matches_home_detail_strict(
    csv_row: dict,
    page_raw: str,
    page_row: dict | None = None,
    extra_product_labels: list[str] | None = None,
    *,
    check_list_term_amount: bool = True,
) -> bool:
    """True only when every available CSV identity field is present on the detail page."""
    policy, address, zip_code = csv_home_match_tokens(csv_row)
    email = _home_verify_email(csv_row)
    name_variants = csv_customer_name_variants(csv_row)
    street_num_match = re.match(r"^(\d+)", address.strip())
    street_num = street_num_match.group(1) if street_num_match else ""
    has_policy = bool(policy)
    has_address = bool(zip_code and street_num)
    has_email = bool(email)
    if not (has_policy or has_address or has_email):
        return False

    page_compact = re.sub(r"\s+", "", page_raw.upper())
    page_lower = page_raw.lower()
    page_norm = normalize_person_name(page_raw)

    policy_hit = has_policy and any(
        tok in page_compact for tok in _home_policy_token_variants(policy)
    )
    # Home loan detail pages do not show the CSV Policy Number (Producer Code is Auto-only),
    # so policy only counts as identity when neither address+zip nor email can be checked.
    if not (has_address or has_email) and not policy_hit:
        return False
    if has_address:
        if zip_code not in page_raw or street_num not in page_raw:
            return False
    if has_email:
        email_ok = any(alias in page_lower for alias in _email_aliases(email))
        if not email_ok and not _autopay_last4_matches(csv_row, page_raw):
            return False
    if name_variants:
        name_ok = False
        for variant in name_variants:
            if variant and variant in page_norm:
                name_ok = True
                break
            parts = variant.split()
            if len(parts) >= 2 and parts[0] in page_norm and parts[-1] in page_norm:
                name_ok = True
                break
        if not name_ok:
            return False

    if page_row is not None and check_list_term_amount:
        csv_term = parse_term_months(row_get_ci(csv_row, "Term", "term"))
        if csv_term is not None and page_row.get("term_months") is not None:
            if not term_matches(csv_term, page_row.get("term_months"), "home"):
                return False
        csv_amount = csv_cost_amount(csv_row)
        if csv_amount is not None and page_row.get("amount") is not None:
            if not amount_matches_soft(csv_amount, page_row.get("amount")):
                return False
    return _home_coverage_confirms(csv_row, page_raw, extra_product_labels)


def find_home_possible_loan_id(
    driver,
    csv_row: dict,
    candidates: list[dict],
    log=None,
    *,
    claimed_ids: LoanIdClaimTracker | None = None,
) -> tuple[str, str]:
    """
    On Home capture miss: open newest HW candidates and strictly verify all CSV fields
    plus Products-tab coverage when the tooltip is visible (same path as recover_home_possible_loans.py).
    Returns (account, note_fragment) for notes only — never treat as accepted loan_id.
    """
    if not _home_has_verify_tokens(csv_row):
        return "", ""
    csv_amount = csv_cost_amount(csv_row)

    def _candidate_sort_key(page_row: dict) -> tuple[int, int]:
        amt_ok = 0
        if csv_amount is not None and amount_matches_soft(csv_amount, page_row.get("amount")):
            amt_ok = 1
        acct = str(page_row.get("account_number") or "").strip()
        acct_num = int(acct) if acct.isdigit() else -1
        return (amt_ok, acct_num)

    ordered = sorted(candidates, key=_candidate_sort_key, reverse=True)
    scan_limit = (
        len(ordered)
        if len(ordered) <= MAX_VIN_DETAIL_LOOKUPS
        else MAX_VIN_DETAIL_LOOKUPS
    )
    for page_row in ordered[:scan_limit]:
        account = str(page_row.get("account_number") or "").strip()
        if not account:
            continue
        if claimed_ids is not None and claimed_ids.contains(account):
            continue
        href = str(page_row.get("loan_href") or "").strip() or loan_detail_url(account)
        if not href:
            continue
        try:
            page_raw, product_labels = _load_home_detail_for_verify(driver, href, log=log)
            if not _page_matches_home_detail_strict(
                csv_row, page_raw, page_row, extra_product_labels=product_labels
            ):
                continue
            acc = account or loan_id_from_url(href)
            if not acc:
                continue
            if claimed_ids is not None and not claimed_ids.try_claim(acc):
                continue
            if log:
                log(f"Home possible loan candidate (Fixes only, not accepted): {acc}")
            return acc, f"possible_loan_id: {acc}"
        except Exception as exc:
            if log:
                log(f"Home possible-loan lookup issue ({href}): {exc}")
    return "", ""


def post_run_accept_home_loan_id(
    driver,
    csv_row: dict,
    candidates: list[dict],
    log=None,
    *,
    claimed_ids: LoanIdClaimTracker | None = None,
) -> tuple[str, str]:
    """QoL-N43: post-run sweep — strict Home verify accepts loan_id (not notes-only)."""
    account, note = find_home_possible_loan_id(
        driver, csv_row, candidates, log=log, claimed_ids=claimed_ids
    )
    if not account:
        return "", note or ""
    if log:
        log(f"Post-run home strict verify accepted loan {account}")
    return account, note or "loan_match_reason: post_run_home_strict"


def _verify_home_on_loan_detail(
    driver,
    csv_row: dict,
    page_row: dict,
    log=None,
) -> bool:
    """Open one loan detail page and confirm Home policy/address/email + Products coverage."""
    href = str(page_row.get("loan_href") or "").strip()
    account = str(page_row.get("account_number") or "").strip()
    if not href and account:
        href = loan_detail_url(account)
    if not href:
        return False
    try:
        page_raw, product_labels = _load_home_detail_for_verify(driver, href, log=log)
        if _page_matches_home_detail_strict(
            csv_row,
            page_raw,
            extra_product_labels=product_labels,
            check_list_term_amount=False,
        ):
            if log:
                acc = account or loan_id_from_url(href)
                log(f"Home policy verified on loan detail page: {acc}")
            return True
    except Exception as exc:
        if log:
            log(f"Home verify issue ({href}): {exc}")
    return False


def confirm_unchecked_name_loans(
    driver,
    csv_row: dict,
    page_rows: list[dict],
    row_mode: str,
    scan: LoanIdentityScan,
    *,
    dealer_slug: str = "",
    log=None,
    get_rows=None,
) -> tuple[str, str, str]:
    """Open name hits once. Accept a post-payment identity match. Flag older ones."""
    is_auto = str(row_mode or "").strip().lower() == "auto"
    is_home = str(row_mode or "").strip().lower() == "home"
    name_rows = filter_loan_rows_by_name(csv_row, page_rows, row_mode)
    if is_home and not name_rows:
        any_name = filter_loan_rows_by_name(
            csv_row, page_rows, row_mode, require_type=False
        )
        name_rows = [
            r
            for r in any_name
            if account_is_newer_than_watermark(
                str(r.get("account_number") or ""), scan.watermark
            )
        ]
        if name_rows and log:
            log("Home list HW badge missing — trying name hits tagged Auto")
    if not name_rows and get_rows is not None and not scan.full_list_checked:
        scan.full_list_checked = True
        try:
            full_rows, _pages = get_rows(full_scan=True)
        except Exception:
            full_rows = []
        if full_rows:
            name_rows = filter_loan_rows_by_name(csv_row, full_rows, row_mode)
            if is_home and not name_rows:
                name_rows = [
                    r
                    for r in filter_loan_rows_by_name(
                        csv_row, full_rows, row_mode, require_type=False
                    )
                    if account_is_newer_than_watermark(
                        str(r.get("account_number") or ""), scan.watermark
                    )
                ]
    if not name_rows and not scan.searched:
        scan.searched = True
        searched = search_loans_list_by_last_name(
            driver, csv_row, log=log, dealer_slug=dealer_slug
        )
        name_rows = filter_loan_rows_by_name(csv_row, searched, row_mode)
        if is_home and not name_rows:
            name_rows = [
                r
                for r in filter_loan_rows_by_name(
                    csv_row, searched, row_mode, require_type=False
                )
                if account_is_newer_than_watermark(
                    str(r.get("account_number") or ""), scan.watermark
                )
            ]

    pending: list[dict] = []
    for page_row in sort_loan_rows_newest_first(name_rows):
        account = str(page_row.get("account_number") or "").strip()
        if account and account not in scan.checked:
            pending.append(page_row)
    for page_row in pending[:MAX_VIN_DETAIL_LOOKUPS]:
        account = str(page_row.get("account_number") or "").strip()
        scan.checked.add(account)
        if is_auto:
            if not _verify_vin_on_loan_detail(driver, csv_row, page_row, log=log):
                scan.reject(account, "vin_detail_gate")
                continue
            dup_kind = "duplicate_vin"
            base_note = "loan_id from vin_detail_page"
            reason = "vin_detail_page"
        elif is_home:
            if not _loan_list_term_matches_row(
                csv_row, page_row, row_mode, dealer_slug=dealer_slug
            ) and log:
                log(
                    f"soft_term_miss: {account} list {page_row.get('term_raw') or page_row.get('term_months')} "
                    f"vs sheet {row_get_ci(csv_row, 'Term', 'term')} — trying detail verify"
                )
            if not _verify_home_on_loan_detail(driver, csv_row, page_row, log=log):
                scan.reject(account, "home_detail_gate")
                continue
            dup_kind = "duplicate_existing"
            base_note = "loan_id from home_detail_page"
            reason = "home_detail_page"
        else:
            continue
        if not account_is_newer_than_watermark(account, scan.watermark):
            scan.reject(account, "below_watermark")
            scan.add_duplicate(dup_kind, account)
            if log:
                log(f"{dup_kind}: existing loan {account}")
            continue
        gap = loan_list_gap_note(
            csv_row, page_row, row_mode, dealer_slug=dealer_slug
        )
        note = f"{base_note}; {gap}" if gap else base_note
        if log:
            log(f"Captured Loan ID: {account}")
        return account, note, reason
    return "", "", ""


def _accept_home_match_with_policy_verify(
    driver,
    csv_row: dict,
    row_mode: str,
    account: str,
    note: str,
    reason: str,
    matched_rows: list[dict],
    page_rows: list[dict],
    log=None,
) -> tuple[str, str, str]:
    """
    Home name/term matches must pass policy, address, and email plus Products-tab
    coverage on the detail page before accept. On fail, scan other name hits.
    """
    is_home = str(row_mode or "").strip().lower() == "home"
    if not is_home or not account:
        return account, note, reason
    if not _home_has_verify_tokens(csv_row):
        if log:
            log("Home loan ID capture skipped — no policy, address+zip, or email to verify")
        return "", "loan_match_reason: home_no_verify_tokens", "home_no_verify_tokens"
    if reason not in (
        "name_term_match",
        "name_term_amount_match",
        "name_match_soft_term",
        "name_match_soft_amount",
        "amount_mismatch",
        "home_detail_page",
    ):
        if log:
            log(
                f"Home loan ID {account} rejected — unverified match reason '{reason}'"
            )
        return "", "loan_match_reason: home_policy_verify_failed", "home_policy_verify_failed"

    if reason == "home_detail_page":
        if _verify_home_loan_account(driver, csv_row, account, log=log):
            return account, "loan_match_reason: home_policy_verified", "home_policy_verified"
        return "", "loan_match_reason: home_policy_verify_failed", "home_policy_verify_failed"

    matched = matched_rows[0] if matched_rows else None
    if matched and _verify_home_on_loan_detail(driver, csv_row, matched, log=log):
        return account, "loan_match_reason: home_policy_verified", "home_policy_verified"

    if log:
        log(
            f"Home name/term match {account} failed policy verify — scanning detail pages"
        )
    candidates = matched_rows if matched_rows else filter_loan_rows_by_name(
        csv_row, page_rows, row_mode
    )
    home_account, home_note = match_loan_by_home_detail_pages(
        driver, csv_row, candidates, log=log
    )
    if home_account:
        return home_account, home_note, "home_detail_page"

    return "", "loan_match_reason: home_policy_verify_failed", "home_policy_verify_failed"


def _gate_loan_id_accept(
    driver,
    csv_row: dict,
    row_mode: str,
    account: str,
    note: str,
    reason: str,
    matched_rows: list[dict],
    page_rows: list[dict],
    log=None,
    *,
    dealer_slug: str = "",
) -> tuple[str, str, str]:
    """Auto VIN verify + Home policy verify before accepting a loans-list match."""
    account, note, reason = _accept_auto_name_match_with_vin_verify(
        driver,
        csv_row,
        row_mode,
        account,
        note,
        reason,
        matched_rows,
        page_rows,
        log=log,
        dealer_slug=dealer_slug,
    )
    if account and str(row_mode or "").strip().lower() == "home":
        account, note, reason = _accept_home_match_with_policy_verify(
            driver,
            csv_row,
            row_mode,
            account,
            note,
            reason,
            matched_rows,
            page_rows,
            log=log,
        )
    return account, note, reason


def match_loan_by_home_detail_pages(
    driver,
    csv_row: dict,
    candidates: list[dict],
    log=None,
) -> tuple[str, str]:
    """Disambiguate Home loans via policy/address/email plus Products-tab coverage."""
    policy, address, zip_code = csv_home_match_tokens(csv_row)
    if not policy and not (address or zip_code) and not _home_verify_email(csv_row):
        return "", ""

    csv_amount = csv_cost_amount(csv_row)

    def _candidate_sort_key(page_row: dict) -> tuple[int, int]:
        amt_ok = 0
        if csv_amount is not None and amount_matches_soft(csv_amount, page_row.get("amount")):
            amt_ok = 1
        acct = str(page_row.get("account_number") or "").strip()
        acct_num = int(acct) if acct.isdigit() else -1
        return (amt_ok, acct_num)

    ordered = sorted(candidates, key=_candidate_sort_key, reverse=True)
    scan_limit = (
        len(ordered)
        if len(ordered) <= MAX_VIN_DETAIL_LOOKUPS
        else MAX_VIN_DETAIL_LOOKUPS
    )
    for page_row in ordered[:scan_limit]:
        href = str(page_row.get("loan_href") or "").strip()
        account = str(page_row.get("account_number") or "").strip()
        if not href and account:
            href = loan_detail_url(account)
        if not href:
            continue
        try:
            page_raw, product_labels = _load_home_detail_for_verify(driver, href, log=log)
            if not _page_matches_home_detail_strict(
                csv_row,
                page_raw,
                extra_product_labels=product_labels,
                check_list_term_amount=False,
            ):
                continue
            acc = account or loan_id_from_url(href)
            if acc and log:
                log(f"Captured Loan ID via Home detail page verify: {acc}")
            return acc, "loan_id from home_detail_page"
        except Exception as exc:
            if log:
                log(f"Home detail lookup issue ({href}): {exc}")
    return "", "loan_match_reason: home_detail_not_found"


def resolve_home_loan_ambiguity(
    driver,
    csv_row: dict,
    matched_rows: list[dict],
    log=None,
) -> tuple[str, str, str]:
    """Home: detail-page match only — never pick newest account without verify."""
    if not matched_rows:
        return "", "", "ambiguous_0"
    home_account, home_note = match_loan_by_home_detail_pages(
        driver, csv_row, matched_rows, log=log
    )
    if home_account:
        return home_account, home_note, "home_detail_page"
    return "", f"loan_match_reason: ambiguous_{len(matched_rows)}", f"ambiguous_{len(matched_rows)}"


def match_loan_account(
    csv_row: dict,
    page_rows: list[dict],
    row_mode: str,
    *,
    dealer_slug: str = "",
) -> tuple[str, str, str, list[dict]]:
    """Return (account_number, note, reason_code, name_matched_rows)."""
    name_variants = csv_customer_name_variants(csv_row)
    csv_amount = csv_cost_amount(csv_row)
    expect_home = str(row_mode or "").strip().lower() == "home"

    if not name_variants:
        return "", "loan_match_reason: missing_name", "missing_name", []

    required: list[dict] = []
    for page_row in page_rows:
        if not page_name_matches_variants(str(page_row.get("name", "")), name_variants):
            continue
        if not _loan_list_term_matches_row(
            csv_row, page_row, row_mode, dealer_slug=dealer_slug
        ):
            continue
        if bool(page_row.get("is_home")) != expect_home:
            continue
        required.append(page_row)

    if not required and expect_home:
        # New Home loans sometimes omit the HW badge; still verify name+term hits.
        for page_row in page_rows:
            if not page_name_matches_variants(str(page_row.get("name", "")), name_variants):
                continue
            if not _loan_list_term_matches_row(
                csv_row, page_row, row_mode, dealer_slug=dealer_slug
            ):
                continue
            required.append(page_row)

    if not required:
        # Soft term: clear single name + Auto/Home type hit (term ignored) for detail verify.
        soft: list[dict] = []
        for page_row in page_rows:
            if not page_name_matches_variants(str(page_row.get("name", "")), name_variants):
                continue
            if bool(page_row.get("is_home")) != expect_home:
                continue
            soft.append(page_row)
        if not soft and expect_home:
            for page_row in page_rows:
                if page_name_matches_variants(str(page_row.get("name", "")), name_variants):
                    soft.append(page_row)
        if len(soft) == 1:
            acc = str(soft[0].get("account_number") or "").strip()
            return (
                acc,
                "loan_match_reason: name_match_soft_term",
                "name_match_soft_term",
                soft,
            )
        return "", "loan_match_reason: no_name_match", "no_name_match", []

    if len(required) == 1:
        acc = str(required[0].get("account_number") or "").strip()
        page_amt = required[0].get("amount")
        if csv_amount is not None and page_amt is not None and not amount_matches_soft(csv_amount, page_amt):
            # Soft amount gate: still hand the single clear name hit to detail verify.
            return (
                acc,
                (
                    f"loan_id soft amount mismatch (CSV {csv_amount:.2f} vs list {page_amt:.2f})"
                ),
                "name_match_soft_amount",
                required,
            )
        return acc, "loan_match_reason: name_term_match", "name_term_match", required

    amount_filtered = [r for r in required if amount_matches_soft(csv_amount, r.get("amount"))]
    if len(amount_filtered) == 1:
        acc = str(amount_filtered[0].get("account_number") or "").strip()
        return acc, "loan_match_reason: name_term_amount_match", "name_term_amount_match", amount_filtered

    if expect_home and csv_amount is not None and amount_filtered:
        required = amount_filtered

    reason = f"ambiguous_{len(required)}"
    return "", f"loan_match_reason: {reason}", reason, required


LOANS_SEARCH_REFINE_MIN_ROWS = 10


def _try_accept_loan_rows(
    driver,
    csv_row: dict,
    row_mode: str,
    page_rows: list[dict],
    scan: LoanIdentityScan,
    *,
    dealer_slug: str = "",
    log=None,
) -> tuple[str, str, str]:
    """Match + detail gate + watermark on one set of list rows. Returns account, note, reason."""
    if not page_rows:
        return "", "", "no_name_match"
    is_auto = str(row_mode or "").strip().lower() == "auto"
    has_vin = bool(csv_vin(csv_row))
    account, note, reason, matched_rows = match_loan_account(
        csv_row, page_rows, row_mode, dealer_slug=dealer_slug
    )
    if (
        log
        and reason in ("name_match_soft_term", "name_match_soft_amount")
        and matched_rows
    ):
        page_row = matched_rows[0]
        acct = str(page_row.get("account_number") or "").strip()
        log(
            f"soft_term_miss: {acct} list {page_row.get('term_raw') or page_row.get('term_months')} "
            f"vs sheet {row_get_ci(csv_row, 'Term', 'term')} — verifying single name hit"
            if reason == "name_match_soft_term"
            else (
                f"soft_amount_miss: {acct} list {page_row.get('amount')} "
                f"vs sheet {csv_cost_amount(csv_row)} — verifying single name hit"
            )
        )
    list_account = str(account or "").strip()
    if list_account and list_account not in scan.checked:
        account, note, reason = _gate_loan_id_accept(
            driver,
            csv_row,
            row_mode,
            account,
            note,
            reason,
            matched_rows,
            page_rows,
            log=log,
            dealer_slug=dealer_slug,
        )
        scan.checked.add(list_account)
        if account and not account_is_newer_than_watermark(account, scan.watermark):
            kind = "duplicate_vin" if is_auto and has_vin else "duplicate_existing"
            scan.add_duplicate(kind, account)
            scan.checked.add(str(account))
            scan.reject(str(account), "below_watermark")
            if log:
                log(f"{kind}: existing loan {account}")
            account = ""
        if account:
            page_row = next(
                (
                    row
                    for row in matched_rows
                    if str(row.get("account_number") or "").strip() == account
                ),
                matched_rows[0] if matched_rows else {"account_number": account},
            )
            gap = loan_list_gap_note(csv_row, page_row, row_mode, dealer_slug=dealer_slug)
            if gap and gap not in note:
                note = f"{note}; {gap}"
            if log:
                log(f"Captured Loan ID: {account}")
            return account, note, reason
        scan.reject(list_account, reason or "detail_gate")
    found_account, found_note, found_reason = confirm_unchecked_name_loans(
        driver,
        csv_row,
        page_rows,
        row_mode,
        scan,
        dealer_slug=dealer_slug,
        log=log,
        get_rows=None,
    )
    if found_account:
        if log:
            log(f"Captured Loan ID: {found_account}")
        return found_account, found_note, found_reason
    return "", "", reason


def _loan_capture_miss_diag(
    csv_row: dict,
    row_mode: str,
    seen_rows: list[dict],
    scan: LoanIdentityScan,
    *,
    pages_tried: int,
) -> str:
    """search_used / pages_tried / watermark / newest_seen plus why each name hit was rejected."""
    variants = csv_customer_name_variants(csv_row)
    expect_home = str(row_mode or "").strip().lower() == "home"
    parts: list[str] = []
    if variants:
        for page_row in sort_loan_rows_newest_first(seen_rows):
            if not page_name_matches_variants(str(page_row.get("name", "")), variants):
                continue
            acct = str(page_row.get("account_number") or "").strip()
            why = scan.rejected.get(acct, "")
            if not why:
                if bool(page_row.get("is_home")) != expect_home:
                    why = "wrong_type_" + ("home" if page_row.get("is_home") else "auto")
                elif not account_is_newer_than_watermark(acct, scan.watermark):
                    why = "below_watermark"
                else:
                    why = "not_checked"
            parts.append(f"{acct} {why}")
            if len(parts) >= 6:
                break
    accounts = [
        int(a)
        for a in (str(r.get("account_number") or "").strip() for r in seen_rows)
        if a.isdigit()
    ]
    diag = (
        f"search_used={'yes' if scan.search_used else 'no'}; pages_tried={pages_tried}; "
        f"watermark={scan.watermark or 'none'}; "
        f"newest_seen={max(accounts) if accounts else 'none'}"
    )
    if parts:
        diag += "; rejected=[" + ", ".join(parts) + "]"
    return diag


def capture_loan_id_from_loans_list(
    driver,
    csv_row: dict,
    row_mode: str,
    log=None,
    *,
    claimed_ids: LoanIdClaimTracker | None = None,
    dealer_slug: str = "",
    loan_id_watermark: str = "",
    max_list_pages: int | None = None,
) -> tuple[str, str, list[dict], int]:
    """Search-first capture: last-name search, page-1 early-stop, re-search poll, deep crawl last."""
    claimed_ids_ref = claimed_ids  # 8.16.17: VIN step skips IDs other rows already claimed
    loans_url = dealer_loans_list_url(dealer_slug)
    scan = LoanIdentityScan(loan_id_watermark)
    # confirm_unchecked_name_loans must not run its own search; this function owns it.
    scan.searched = True
    seen: dict[str, dict] = {}
    pages_tried = 0
    last_reason = "no_name_match"
    first = str(row_get_ci(csv_row, "Customer First Name", "First Name") or "").strip()
    last = str(row_get_ci(csv_row, "Customer Last Name", "Last Name") or "").strip()
    if log:
        log(f"Capturing Loan ID from loans list ({loans_url})…")

    def _result(account: str, note: str) -> tuple[str, str, list[dict], int]:
        return account, note, list(seen.values()), max(pages_tried, 1)

    def _try(rows: list[dict]) -> tuple[str, str] | None:
        nonlocal last_reason
        for r in rows:
            acct = str(r.get("account_number") or "").strip()
            if acct:
                seen[acct] = r
        if not rows:
            return None
        account, note, reason = _try_accept_loan_rows(
            driver, csv_row, row_mode, rows, scan, dealer_slug=dealer_slug, log=log
        )
        if reason:
            last_reason = reason
        return (account, note) if account else None

    def _open_page_one() -> list[dict]:
        nonlocal pages_tried
        safe_get(driver, loans_url, log=log, wait_ready=False)
        _pause(1.0)
        pages_tried = max(pages_tried, 1)
        return parse_loans_list_rows(driver)

    def _search_box_ready() -> bool:
        return True  # 8.16.17: search is a GET URL, no box to wait for

    def _step_log(step: str, started: float, outcome: str) -> None:
        if log:
            log(f"loan_capture_step {step}: {outcome} ({time.monotonic() - started:.1f}s)")

    def _log_rejected_page1(rows: list[dict]) -> None:
        """Log page-1 name hits that failed soft/hard gates (training target #7)."""
        if not log:
            return
        variants = csv_customer_name_variants(csv_row)
        if not variants:
            return
        expect_home = str(row_mode or "").strip().lower() == "home"
        for page_row in sort_loan_rows_newest_first(rows):
            if not page_name_matches_variants(str(page_row.get("name", "")), variants):
                continue
            acct = str(page_row.get("account_number") or "").strip()
            why = scan.rejected.get(acct, "")
            if not why:
                if bool(page_row.get("is_home")) != expect_home:
                    why = "wrong_type_" + ("home" if page_row.get("is_home") else "auto")
                elif not account_is_newer_than_watermark(acct, scan.watermark):
                    why = "below_watermark"
                elif not _loan_list_term_matches_row(
                    csv_row, page_row, row_mode, dealer_slug=dealer_slug
                ):
                    why = "term_soft_candidate"
                else:
                    why = "pending_or_unverified"
            log(f"rejected page-1 candidate: {acct} ({why})")

    def _search_tick() -> tuple[str, str] | None:
        if not last or not _search_box_ready():
            return None
        scan.search_used = True
        rows = search_loans_list_by_last_name(driver, csv_row, log=log, dealer_slug=dealer_slug)
        hit = _try(rows)
        if hit:
            return hit
        ambiguous = last_reason.startswith("ambiguous") or (
            len(rows) >= LOANS_SEARCH_REFINE_MIN_ROWS
            and not filter_loan_rows_by_name(csv_row, rows, row_mode)
        )
        if ambiguous and first and _search_box_ready():
            return _try(
                search_loans_list_by_last_name(
                    driver, csv_row, log=log, query=f"{first} {last}", dealer_slug=dealer_slug
                )
            )
        return None

    is_auto = str(row_mode or "").strip().lower() == "auto"
    hit = None
    # STEP 2a (8.16.17): VIN search — one GET, exact VIN, watermark + claim gate. Re-polls briefly
    # because a brand-new loan can take a few seconds to show on the list.
    if is_auto and len(csv_vin(csv_row)) >= 11:
        t0 = time.monotonic()
        vin_reason = "vin_search_none"
        for attempt in range(VIN_SEARCH_ATTEMPTS):
            try:
                vrows = search_loans_list_by_vin(driver, csv_row, log=log, dealer_slug=dealer_slug)
            except Exception as exc:
                vrows, vin_reason = [], f"vin_search_error {exc}"
            for r in vrows:
                acct = str(r.get("account_number") or "").strip()
                if acct:
                    seen[acct] = r
            acct, vin_reason = pick_vin_search_row(vrows, loan_id_watermark, claimed_ids_ref)
            if acct:
                _step_log("2a vin_search", t0, f"HIT {acct}")
                scan.checked.add(acct)
                return _result(acct, "loan_match_reason: vin_search_exact")
            if vin_reason.startswith("ambiguous") or vin_reason == "vin_search_existing_only":
                break
            if time.monotonic() - t0 >= VIN_SEARCH_MAX_SEC:
                vin_reason = "vin_search_timeout"
                break
            time.sleep(LOAN_LIST_POLL_INTERVAL_SEC)
        last_reason = vin_reason if vin_reason.startswith("ambiguous") else last_reason
        _step_log("2a vin_search", t0, f"MISS {vin_reason}")

    # (8.16.17: no separate page-1 load here; the search URL is the navigation.)
    # STEP 2b/3: last-name search (fixed) + normalized name match, confirmed by VIN (Auto)
    # or address + email/card last 4 (Home) on the loan page.
    t0 = time.monotonic()
    hit = _search_tick()
    _step_log("2b/3 name_search", t0, f"HIT {hit[0]}" if hit else f"MISS {last_reason}")
    if hit:
        return _result(*hit)
    # STEP 4: Page-1 / newest-above-watermark early-stop (term soft via match_loan_account).
    if not hit:
        t0 = time.monotonic()
        try:
            page_rows = _open_page_one()
        except Exception as exc:
            if log:
                log(f"Loans list page-1 refresh issue: {exc}")
            page_rows = []
        _log_rejected_page1(page_rows)
        hit = _try(page_rows)
        _step_log("4 page1_watermark", t0, f"HIT {hit[0]}" if hit else f"MISS {last_reason}")

    # Short wait + re-search (do not re-paginate page-1 in a loop).
    t0 = time.monotonic()
    deadline = time.monotonic() + LOAN_LIST_FAST_POLL_SEC
    while not hit and time.monotonic() < deadline:
        time.sleep(LOAN_LIST_POLL_INTERVAL_SEC)
        hit = _search_tick()
    if hit:
        _step_log("4b re_search_poll", t0, f"HIT {hit[0]}")
        return _result(*hit)
    _step_log("4b re_search_poll", t0, f"MISS {last_reason} (timeout {int(LOAN_LIST_FAST_POLL_SEC)}s)")

    t0 = time.monotonic()
    page_cap = max(1, int(max_list_pages if max_list_pages is not None else MAX_LOANS_LIST_PAGES))
    if log:
        log(
            f"Loan ID not on search / page 1 after {int(LOAN_LIST_FAST_POLL_SEC)}s — "
            f"one bounded scan (max {page_cap} pages)"
        )
    try:
        safe_get(driver, loans_url, log=log, wait_ready=False)
        _pause(1.0)
        prev_accounts: set[str] = set()
        for page_no in range(1, page_cap + 1):
            rows = parse_loans_list_rows(driver)
            accounts = {str(r.get("account_number") or "").strip() for r in rows} - {""}
            if not rows or accounts == prev_accounts:
                break
            prev_accounts = accounts
            pages_tried = max(pages_tried, page_no)
            page_url = str(getattr(driver, "current_url", "") or "")
            hit = _try(rows)
            if hit:
                _step_log("5 deep_scan", t0, f"HIT {hit[0]} page {page_no}")
                return _result(*hit)
            if page_url and str(getattr(driver, "current_url", "") or "") != page_url:
                safe_get(driver, page_url, log=log, wait_ready=False)
                _pause(1.0)
            if page_no >= page_cap or not _click_loans_list_next_page(driver, log=log):
                break
    except Exception as exc:
        if log:
            log(f"Bounded loans scan issue: {exc}")
    scan.full_list_checked = True
    _step_log("5 deep_scan", t0, f"MISS {last_reason} ({pages_tried} pages)")

    reason = last_reason
    if not (
        reason.startswith("ambiguous")
        or reason
        in (
            "no_name_match",
            "name_term_vin_failed",
            "home_detail_not_found",
            "home_policy_verify_failed",
            "home_no_verify_tokens",
            "thank_you_home_verify_failed",
        )
    ):
        reason = "list_timeout"
    note = f"loan_match_reason: {reason}"
    if scan.duplicate_notes:
        note += "; " + "; ".join(scan.duplicate_notes)
    diag = _loan_capture_miss_diag(
        csv_row, row_mode, list(seen.values()), scan, pages_tried=pages_tried
    )
    note += "; " + diag
    cands = [
        f"{r.get('account_number')} {r.get('name')}"
        for r in sort_loan_rows_newest_first(list(seen.values()))
        if page_name_matches_variants(str(r.get("name", "")), csv_customer_name_variants(csv_row))
        and account_is_newer_than_watermark(str(r.get("account_number") or ""), scan.watermark)
    ][:6]
    note += "; MANUAL_LOOKUP candidates=[" + ", ".join(cands) + "]"
    if log:
        log(f"Loan ID capture miss: {diag}")
    return "", note, list(seen.values()), max(pages_tried, 1)


def capture_loan_id_post_run(
    driver,
    csv_row: dict,
    row_mode: str,
    log=None,
    *,
    dealer_slug: str = "",
    loan_id_watermark: str = "",
    claimed_ids: LoanIdClaimTracker | None = None,
) -> tuple[str, str, list[dict], int]:
    """Primary loans-list capture plus post-run Home strict accept and Auto extended scan."""
    acct, note, list_rows, pages = capture_loan_id_from_loans_list(
        driver,
        csv_row,
        row_mode,
        log=log,
        dealer_slug=dealer_slug,
        loan_id_watermark=loan_id_watermark,
    )
    if acct:
        return acct, note, list_rows, pages

    mode = str(row_mode or "").strip().lower()
    if mode == "home" and list_rows:
        if log:
            log("Post-run: trying Home strict detail verify on list candidates…")
        home_acct, home_note = post_run_accept_home_loan_id(
            driver, csv_row, list_rows, log=log, claimed_ids=claimed_ids
        )
        if home_acct:
            return home_acct, home_note, list_rows, pages

    if mode == "auto":
        extended = MAX_LOANS_LIST_PAGES + POST_RUN_EXTRA_LOANS_LIST_PAGES
        if log:
            log(f"Post-run: extended Auto loans scan (max {extended} pages)…")
        acct2, note2, list_rows2, pages2 = capture_loan_id_from_loans_list(
            driver,
            csv_row,
            row_mode,
            log=log,
            dealer_slug=dealer_slug,
            loan_id_watermark=loan_id_watermark,
            max_list_pages=extended,
        )
        if acct2:
            return acct2, note2, list_rows2, pages2
        list_rows = list_rows2 or list_rows
        note = note2 or note
        pages = max(pages, pages2)

        # 10/29 VIN fallback: no list name matched (e.g. "Rebecca/Thomas Deacons"). Check only
        # unclaimed Auto loans created during this run, by VIN on each loan's own page.
        seen_rows = {
            str(r.get("account_number") or ""): r for r in (list(list_rows or []) + list(list_rows2 or []))
        }
        candidates = vin_fallback_window_candidates(
            csv_row, list(seen_rows.values()), loan_id_watermark, claimed_ids
        )
        if candidates:
            if log:
                log(
                    f"Post-run: VIN fallback — checking {len(candidates)} unclaimed loan(s) "
                    f"above watermark {loan_id_watermark}…"
                )
            acct3, note3 = find_loan_by_vin_in_window(
                driver, csv_row, candidates, dealer_slug=dealer_slug, log=log
            )
            if acct3:
                return acct3, note3, list_rows, pages

    return "", note, list_rows, pages


def _dispatch_change_and_blur(driver, el) -> None:
    try:
        driver.execute_script(
            """
          arguments[0].dispatchEvent(new Event('change', {bubbles:true}));
          arguments[0].dispatchEvent(new Event('input', {bubbles:true}));
        """,
            el,
        )
        driver.execute_script("arguments[0].blur();", el)
    except Exception:
        pass


def pick_from_dropdown_by_text_like(select_el, target_text, fallbacks=None):
    sel = Select(select_el)
    options = [o.text.strip() for o in sel.options if o.text and o.text.strip()]
    target = str(target_text or "").strip()
    if not target:
        return None
    if target in options:
        sel.select_by_visible_text(target)
        return target
    matches = get_close_matches(target, options, n=1, cutoff=0.5)
    if matches:
        sel.select_by_visible_text(matches[0])
        return matches[0]
    for fb in fallbacks or ():
        fb = str(fb).strip()
        if fb in options:
            sel.select_by_visible_text(fb)
            return fb
        matches = get_close_matches(fb, options, n=1, cutoff=0.5)
        if matches:
            sel.select_by_visible_text(matches[0])
            return matches[0]
    return None


def pick_deductible_option(select_el, csv_value):
    """Pick deductible by visible text / dollar amount; fallback to first real option."""
    sel = Select(select_el)
    options = []
    for o in sel.options:
        text = (o.text or "").strip()
        val = (o.get_attribute("value") or "").strip()
        if not text and not val:
            continue
        if text.lower() in ("select", "choose"):
            continue
        options.append((text, val, o))

    real = [(t, v, o) for t, v, o in options if t or v]
    if not real:
        return None

    raw = str(csv_value or "").strip()
    if raw:
        # Exact visible text
        for t, v, o in real:
            if t == raw:
                sel.select_by_visible_text(t)
                return t
        # Normalize money: plain or $-formatted amounts → compare digits
        want_digits = re.sub(r"[^\d.]", "", raw)
        if want_digits:
            for t, v, o in real:
                opt_digits = re.sub(r"[^\d.]", "", t or "")
                if not opt_digits:
                    continue
                matched = opt_digits == want_digits
                if not matched:
                    try:
                        matched = float(opt_digits) == float(want_digits)
                    except ValueError:
                        matched = False
                if matched:
                    if t:
                        sel.select_by_visible_text(t)
                    else:
                        sel.select_by_value(v)
                    return t or v
        matches = get_close_matches(raw, [t for t, _, _ in real if t], n=1, cutoff=0.45)
        if matches:
            sel.select_by_visible_text(matches[0])
            return matches[0]

    # Fallback: first non-empty option (e.g. only one deductible)
    t, v, o = real[0]
    if t:
        sel.select_by_visible_text(t)
        return t
    sel.select_by_value(v)
    return v


def select_first_nonempty_option(select_el):
    sel = Select(select_el)
    for o in sel.options:
        t = (o.text or "").strip()
        if t and not _region_option_is_placeholder(t):
            sel.select_by_visible_text(t)
            return t
    return None


def choose_payment_date(select_el, csv_value):
    sel = Select(select_el)
    opts = [(o.get_attribute("value"), (o.text or "").strip()) for o in sel.options]

    def to_iso(d):
        t = str(d).replace("\\", "/").replace("-", "/")
        parts = t.split("/")
        if len(parts) == 3:
            mm, dd, yyyy = parts
            return f"{int(yyyy):04d}-{int(mm):02d}-{int(dd):02d}"
        return None

    iso = to_iso(csv_value)
    if iso:
        for v, _ in opts:
            if v == iso:
                sel.select_by_value(v)
                return v

    digits = only_digits(csv_value)
    target_day = None
    if digits:
        try:
            target_day = int(digits[-2:] if len(digits) > 2 else digits)
        except ValueError:
            target_day = None
    if target_day is not None:
        for v, label in opts:
            mmddyyyy = label.replace("-", "/").split("/")
            dd = None
            if len(mmddyyyy) >= 2:
                try:
                    dd = int(only_digits(mmddyyyy[1]) or only_digits(mmddyyyy[0]))
                except ValueError:
                    dd = None
            if dd == target_day or (v and v.endswith(f"-{target_day:02d}")):
                sel.select_by_value(v)
                return v
            if label and str(target_day) in label.split()[0:1]:
                sel.select_by_value(v)
                return v
    # fallback: first non-empty
    for v, label in opts:
        if v:
            sel.select_by_value(v)
            return v
    return None


def stale_element_should_retry(reached_payment: bool, attempt: int) -> bool:
    """FS-B37: one in-row restart before payment. Never after payment (would submit twice)."""
    return (not reached_payment) and attempt < 1


def robust_click(driver, el) -> None:
    try:
        el.click()
    except Exception:
        driver.execute_script("arguments[0].click();", el)


_BEFOREUNLOAD_CDP_SCRIPT = """
window.onbeforeunload = null;
window.addEventListener('beforeunload', function(e) {
    e.stopImmediatePropagation();
}, true);
"""

_CHROMEISH_ERROR_MARKERS = (
    "chrome crashed",
    "browser restart needed",
    "invalid session id",
    "chrome not reachable",
    "disconnected: not connected",
    "session deleted",
    # 8.16.19: a closed/killed browser window surfaces as these, not "chrome crashed".
    # Without them the worker kept its dead browser and failed every later row.
    "no such window",
    "target window already closed",
    "web view not found",
    "connection aborted",
    "remotedisconnected",
    "max retries exceeded",
    "connection refused",
    "failed to establish a new connection",
)

_CHROMEISH_DIALOG_MARKERS = (
    "beforeunload",
    "unexpected dialog",
    "unexpected alert",
)


def inject_beforeunload_guard(driver) -> None:
    """Neutralize leave-page prompts on every new document (Chrome 152+)."""
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": _BEFOREUNLOAD_CDP_SCRIPT},
        )
    except Exception:
        pass


def _dismiss_blocking_prompt(driver, timeout: float = 0.5) -> bool:
    try:
        WebDriverWait(driver, timeout).until(EC.alert_is_present())
        alert = driver.switch_to.alert
        text = (alert.text or "").strip()
        alert.accept()
        return bool(text or True)
    except TimeoutException:
        return False
    except Exception:
        return False


def _wait_document_ready(driver, timeout: float = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if driver.execute_script("return document.readyState") == "complete":
                return
        except Exception:
            pass
        _pause(0.5)


def _navigation_dialog_error(exc: BaseException) -> bool:
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _CHROMEISH_DIALOG_MARKERS)


def safe_get(driver, url, *, log=None, wait_ready: bool = True) -> None:
    """Navigate with one alert/beforeunload recovery attempt before surfacing."""
    last_exc: BaseException | None = None
    for attempt in range(2):
        try:
            driver.get(url)
            if wait_ready:
                _wait_document_ready(driver)
            return
        except UnexpectedAlertPresentException as exc:
            last_exc = exc
            if log:
                log(f"Navigation alert on attempt {attempt + 1}: {exc}")
            _dismiss_blocking_prompt(driver)
        except WebDriverException as exc:
            if not _navigation_dialog_error(exc):
                raise
            last_exc = exc
            if log:
                log(f"Navigation dialog on attempt {attempt + 1}: {exc}")
            _dismiss_blocking_prompt(driver)
    if last_exc is not None:
        raise last_exc


def is_chromeish_browser_error(error_str: str) -> bool:
    low = str(error_str or "").lower()
    if any(marker in low for marker in _CHROMEISH_ERROR_MARKERS):
        return True
    return any(marker in low for marker in _CHROMEISH_DIALOG_MARKERS)


def set_input_exact(el, text, driver=None) -> None:
    type_text(el, text, clear=True)
    if driver is not None:
        _dispatch_change_and_blur(driver, el)


def type_text(el, text, clear: bool = True) -> None:
    """Type into an input slowly so the UI and human watcher can keep up."""
    s = "" if text is None else str(text)
    if clear:
        try:
            el.clear()
        except Exception:
            pass
        try:
            el.send_keys(Keys.CONTROL, "a")
            el.send_keys(Keys.DELETE)
        except Exception:
            pass
    if not s:
        _pause(0.4)
        return
    for ch in s:
        el.send_keys(ch)
        if TYPE_CHAR_DELAY:
            time.sleep(TYPE_CHAR_DELAY)
    _pause(0.6)


def _select_term_by_months(term_select_el, months_str: str) -> str | None:
    """Prefer /250,000 labels; fall back to known visible labels."""
    months = only_digits(months_str) or "36"
    if months not in ("36", "48", "60"):
        m = re.search(r"\d+", str(months_str))
        months = m.group(0) if m else "36"

    sel = Select(term_select_el)
    options = [(o.get_attribute("value"), (o.text or "").strip()) for o in sel.options]

    preferred = TERM_VISIBLE_LABELS.get(months)
    if preferred:
        for v, text in options:
            if text == preferred or preferred.lower() in text.lower():
                sel.select_by_visible_text(text)
                return text
        for v, text in options:
            if "/250,000" in text and months in text:
                sel.select_by_visible_text(text)
                return text
        for v, text in options:
            if months in text:
                sel.select_by_visible_text(text)
                return text

    try:
        sel.select_by_visible_text(TERM_VISIBLE_LABELS.get(months, f"{months} months"))
        return TERM_VISIBLE_LABELS.get(months)
    except Exception:
        return None


def _norm_city(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def _region_option_city_part(text: str) -> str:
    """8.16.10: PrivateCompany2 option text is '<city>, <county>, <state>' (county may be blank)."""
    return str(text or "").split(",")[0].strip()


def _region_option_is_placeholder(text: str) -> bool:
    low = _norm_city(text)
    if low in ("", "select city", "choose", "select"):
        return True
    # 8.16.10: ', Linn, IA' / ', , IA' carry an empty city value - selecting one
    # leaves quote_customer_attributes_city blank ("Customer City can't be blank").
    return not _region_option_city_part(text)


_CITY_WORD_ALIASES = {"saint": "st", "ste": "st", "sainte": "st", "fort": "ft", "mount": "mt", "mt.": "mt"}


def _canon_city(text: str) -> str:
    low = re.sub(r"[^a-z0-9 ]+", " ", str(text or "").lower())
    words = [_CITY_WORD_ALIASES.get(w, w) for w in low.split()]
    return " ".join(words)


def _region_option_matches_city(option: str, target: str) -> bool:
    """8.16.10: match on the option's city part only (never on county/state)."""
    if not target:
        return False
    city = _canon_city(_region_option_city_part(option))
    want = _canon_city(str(target).split(",")[0])
    if not city or not want:
        return False
    if city == want:
        return True
    if min(len(city), len(want)) >= 4 and (want in city or city in want):
        return True
    return bool(get_close_matches(want, [city], n=1, cutoff=0.8))


def list_region_city_matches_from_options(options: list[str], target_city: str) -> list[str]:
    """All region_select options matching target city, in dropdown order."""
    cleaned = [o for o in options if o and not _region_option_is_placeholder(o)]
    target = str(target_city or "").strip()
    if not target:
        return cleaned[:1] if cleaned else []
    return [o for o in cleaned if _region_option_matches_city(o, target)]


def list_region_city_matches(region_select_el, target_city: str) -> list[str]:
    sel = Select(region_select_el)
    options = [o.text.strip() for o in sel.options if o.text and o.text.strip()]
    return list_region_city_matches_from_options(options, target_city)


def select_region_city_option(region_select_el, option_text: str, driver) -> None:
    Select(region_select_el).select_by_visible_text(option_text)
    _dispatch_change_and_blur(driver, region_select_el)


def _match_kind_for_city_option(option: str, target: str) -> str:
    if not target:
        return "fallback"
    if option == target or _norm_city(option) == _norm_city(target):
        return "exact"
    if _norm_city(target) in _norm_city(option) or _norm_city(option) in _norm_city(target):
        return "substring"
    if get_close_matches(target, [option], n=1, cutoff=0.45):
        return "fuzzy"
    token = target.split(",")[0].strip()
    if token and _norm_city(token) in _norm_city(option):
        return "token"
    return "fallback"


def _is_postal_code_pushback(message: str) -> bool:
    low = str(message or "").lower()
    return "postal code" in low and "invalid" in low


def select_city_best_effort(region_select_el, target_city: str) -> tuple[str | None, str]:
    """Return (chosen option text, match_kind). match_kind: exact|substring|fuzzy|token|fallback|empty."""
    target = str(target_city or "").strip()
    if not target:
        chosen = select_first_nonempty_option(region_select_el)
        return chosen, "fallback" if chosen else "empty"

    matches = list_region_city_matches(region_select_el, target)
    if matches:
        chosen = matches[0]
        Select(region_select_el).select_by_visible_text(chosen)
        return chosen, _match_kind_for_city_option(chosen, target)
    chosen = select_first_nonempty_option(region_select_el)
    return chosen, "fallback" if chosen else "empty"


def _privatecompany2_city_blank_message(text: str) -> bool:
    low = str(text or "").lower()
    return "city" in low and ("blank" in low or "can't be blank" in low or "cannot be blank" in low)


def _strip_chromedriver_stacktrace(msg: str) -> str:
    lines = str(msg or "").splitlines()
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("Stacktrace:"):
            break
        if "chromedriver!" in stripped or stripped.startswith("(") and "No symbol" in stripped:
            continue
        if stripped.startswith("Message:"):
            rest = stripped.split("Message:", 1)[-1].strip()
            if rest:
                out.append(rest)
            continue
        if stripped:
            out.append(stripped)
    return " ".join(out).strip() or "Page element wait timed out"


def _select_city_with_fallback(driver, logger, target_city, wait_seconds=8.0):
    """Auto bot city handling — prefers region_select then text input."""
    end = time.time() + wait_seconds
    while time.time() < end:
        try:
            el = driver.find_element(By.ID, "region_select")
            if el.is_displayed():
                chosen, _match_kind = select_city_best_effort(el, target_city)
                if chosen:
                    logger(f"City chosen via select: {chosen}")
                    return chosen
        except Exception:
            pass
        try:
            city_input = driver.find_element(By.ID, "quote_customer_attributes_city")
            if city_input.is_displayed():
                set_input_exact(city_input, target_city, driver)
                logger(f"City set via text input: {target_city}")
                return target_city
        except Exception as e:
            logger(f"City text-input fallback failed: {e}")
        _pause(1.0)
    return None


class ConversionFailure(Exception):
    """Structured row failure for Complete CSV error_type + error_message."""

    def __init__(
        self,
        error_type: str,
        error_message: str,
        *,
        payment_stage: str = "",
        primary_failure: str = "",
    ):
        self.error_type = error_type
        self.error_message = error_message
        self.payment_stage = payment_stage
        self.primary_failure = primary_failure
        super().__init__(error_message)


# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------

class PrivateCompany2Bot:
    def __init__(self, logger, headless=False, mode="auto", low_resource=False, privatecompany2_store: str = ""):
        self.logger = logger
        self.mode = mode
        self.low_resource = bool(low_resource)
        self.app_ref = None
        self.creds = None
        self.driver = None
        self.wait = None
        self._watch_stop = threading.Event()
        self._pause_protection_next = threading.Event()
        self.abort_current = threading.Event()
        self._threads = []
        self._last_cost_selector = ""
        self._cost_catalog = ""
        self._cost_finance_limit = None
        self._last_protection_step = ""
        self._last_wait_context = ""
        self._last_wait_timeout = 25
        self._city_csv_value = ""
        self._city_zip_value = ""
        self._city_selected = ""
        self._city_match_kind = ""
        self._region_city_candidates: list[str] = []
        self._region_city_index = 0
        self._region_city_retry_note = ""
        self._city_live_retry = False
        self._city_retry_count = 0
        self._city_requery_done = False
        self._city_state_value = ""
        self._payment_live_retry = False
        self.live_autofix_retry = True
        # PROPOSAL (popup guard)
        self._guard_row: dict | None = None
        self._pending_dup_failure = None  # ConversionFailure raised later from check_abort() (watcher thread case)
        self._dup_modal_accepted = False
        self._guard_lock = threading.RLock()  # re-entrant: _ensure_city_after_duplicate_modal may re-enter the modal handler
        self.loan_id_claims: LoanIdClaimTracker | None = None
        self.runs_dir: str | None = None
        self.dealer_slug = resolve_dealer_slug(privatecompany2_store)
        self._init_driver(headless=headless, low_resource=self.low_resource)
        self.wait = WebDriverWait(self.driver, 25)

    def log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.logger(f"[{ts}] {msg}")

    def wait_if_paused(self) -> None:
        if self.app_ref and getattr(self.app_ref, "paused", None):
            while self.app_ref.paused.is_set():
                time.sleep(0.3)

    def check_abort(self) -> None:
        pending = getattr(self, "_pending_dup_failure", None)
        if pending is not None:  # PROPOSAL: popup guard blocked a Yes click (possibly from the watcher thread)
            raise pending
        if self.abort_current.is_set():
            raise RuntimeError("Aborting current conversion (credit inquiry outdated).")
        stop_ev = getattr(self, "stop_event", None)
        if stop_ev is not None and getattr(stop_ev, "is_set", lambda: False)():
            raise RuntimeError("Stopped by operator.")

    def _find_chromium_binary(self) -> str | None:
        cfg_path = find_config_path()
        if cfg_path:
            try:
                cfg = ConfigParser()
                cfg.read(cfg_path)
                if cfg.has_section("BROWSER") and cfg.has_option("BROWSER", "chromium_path"):
                    custom = cfg.get("BROWSER", "chromium_path").strip()
                    if custom and os.path.exists(custom):
                        return custom
            except Exception:
                pass
        possible = [
            r"C:\Program Files\Chromium\Application\chromium.exe",
            r"C:\Program Files (x86)\Chromium\Application\chromium.exe",
            os.path.expanduser(r"~\AppData\Local\Chromium\Application\chromium.exe"),
            r"C:\chromium\chromium.exe",
        ]
        for path in possible:
            if os.path.exists(path):
                return path
        return None

    def _init_driver(self, headless=False, low_resource=None) -> None:
        if low_resource is None:
            low_resource = getattr(self, "low_resource", False)
        opts = Options()
        chromium = self._find_chromium_binary()
        if chromium:
            opts.binary_location = chromium
            self.log(f"Using Chromium: {chromium}")
        else:
            self.log("Chromium not found, falling back to Chrome")
        if headless:
            opts.add_argument("--headless=new")
        if low_resource:
            opts.add_argument("--window-size=1280,720")
            opts.add_argument("--disable-background-networking")
            opts.add_argument("--disable-default-apps")
            opts.add_argument("--disable-sync")
            opts.add_argument("--mute-audio")
        else:
            opts.add_argument("--start-maximized")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--disable-extensions")
        opts.add_argument("--disable-notifications")
        opts.add_experimental_option("excludeSwitches", ["enable-logging", "enable-automation"])
        opts.add_experimental_option("useAutomationExtension", False)
        opts.add_experimental_option(
            "prefs",
            {
                "credentials_enable_service": False,
                "profile.password_manager_enabled": False,
                "autofill.credit_card_enabled": False,
                "autofill.profile_enabled": False,
                "payments.can_make_payment_enabled": False,
            },
        )
        try:
            opts.unhandled_prompt_behavior = "accept"
        except Exception:
            pass
        try:
            opts.set_capability("unhandledPromptBehavior", "accept")
        except Exception:
            pass
        self.driver = bind_safe_quit(webdriver.Chrome(options=opts))
        inject_beforeunload_guard(self.driver)
        _bind_pause_driver(self.driver)

    def restart_browser_and_login(self) -> None:
        self.log("Recycling browser session and re-logging in…")
        self.stop_watchers()
        try:
            self.driver.quit()
        except Exception:
            pass
        headless = False
        if self.app_ref is not None:
            headless = bool(self.app_ref.headless.get())
        self._init_driver(headless=headless, low_resource=self.low_resource)
        self.wait = WebDriverWait(self.driver, 25)
        if self.creds:
            email, password = self.creds
            self.sign_in(email, password)
        self.start_watchers()
        self.log("Watchers restarted after recycle.")

    def close(self) -> None:
        self.stop_watchers()
        try:
            self.driver.quit()
        except Exception:
            pass

    def _set_wait_context(self, sel, timeout: int) -> None:
        self._last_wait_context = str(sel)
        self._last_wait_timeout = int(timeout)

    def wait_present(self, by, sel, timeout=25):
        self._set_wait_context(sel, timeout)
        return WebDriverWait(self.driver, timeout).until(EC.presence_of_element_located((by, sel)))

    def wait_visible(self, by, sel, timeout=25):
        self._set_wait_context(sel, timeout)
        return WebDriverWait(self.driver, timeout).until(EC.visibility_of_element_located((by, sel)))

    def wait_clickable(self, by, sel, timeout=25):
        self._set_wait_context(sel, timeout)
        return WebDriverWait(self.driver, timeout).until(EC.element_to_be_clickable((by, sel)))

    def _check_chrome_alive(self) -> bool:
        try:
            _ = self.driver.title
            return True
        except Exception:
            return False

    def _wait_page_ready(self, timeout=30) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.driver.execute_script("return document.readyState") == "complete":
                    return
            except Exception:
                pass
            _pause(0.5)

    # --- watchers ---------------------------------------------------------

    def start_watchers(self) -> None:
        self._watch_stop.clear()
        targets = [
            self._watch_protection_fields_next,
            self._watch_credit_inquiry_outdated,
            self._watch_skip_address_and_next,
            self._watch_customer_email_confirm,
            self._watch_mobile_phone_verification,
        ]
        for fn in targets:
            t = threading.Thread(target=fn, daemon=True)
            t.start()
            self._threads.append(t)

    def stop_watchers(self) -> None:
        self._watch_stop.set()
        self._threads = []

    def _has_protection_information(self) -> bool:
        try:
            for e in self.driver.find_elements(
                By.XPATH, "//h2[normalize-space()='Protection Information']"
            ):
                try:
                    if e.is_displayed():
                        return True
                except Exception:
                    continue
            return False
        except Exception:
            return False

    def click_protection_options_next(self, log_prefix="") -> bool:
        d = self.driver
        selectors = (
            (By.ID, "protection_options_next"),
            (By.CSS_SELECTOR, "input.submit-section#protection_options_next"),
            (By.CSS_SELECTOR, "#protection_options_next"),
        )
        last_err: Exception | None = None
        for by, sel in selectors:
            try:
                btn = self.wait_clickable(by, sel, timeout=8)
                d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
                _pause(0.2)
                robust_click(d, btn)
                if log_prefix:
                    self.log(f"{log_prefix}Protection Information detected → clicking Next")
                _pause(0.5)
                return True
            except Exception as e:
                last_err = e
        for by, sel in selectors:
            try:
                for btn in d.find_elements(by, sel):
                    try:
                        if not btn.is_displayed():
                            continue
                    except Exception:
                        continue
                    d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
                    _pause(0.2)
                    d.execute_script("arguments[0].click();", btn)
                    if log_prefix:
                        self.log(
                            f"{log_prefix}Protection Information detected → clicking Next (JS)"
                        )
                    _pause(0.5)
                    return True
            except Exception as e:
                last_err = e
        self.log(f"Protection options interim Next issue: {last_err}")
        return False

    def _advance_protection_information_page(self, row, log_prefix: str = "ProtectionInfo: ") -> str:
        """On Protection Information: Auto types Policy Number; Home clicks Next only."""
        if not self._has_protection_information():
            return ""
        note = ""
        with self._hold_protection_next():
            if self.mode == "auto":
                note = self._enter_producer_code_number_auto(row)
        self.click_protection_options_next(log_prefix=log_prefix)
        return note

    def _advance_protection_information_home_if_present(
        self, row, log_prefix: str = ""
    ) -> str:
        """Home only: click #protection_options_next when Protection Information is shown."""
        if self.mode == "auto":
            return ""
        note = ""
        prefix = log_prefix or "ProtectionInfo: "
        for _ in range(8):
            self.check_abort()
            if self._payment_step_controls_present():
                return note
            if not self._has_protection_information():
                return note
            step_note = self._advance_protection_information_page(row, log_prefix=prefix)
            if step_note:
                note = step_note
            _pause(0.8)
        if self._has_protection_information():
            self.log(f"{prefix}Protection Information still visible after Next attempts")
        return note

    def _payment_schedule_controls_present(self) -> bool:
        """True when Auto/Home payment schedule fields are on screen."""
        d = getattr(self, "driver", None)
        if d is None:
            return False
        try:
            for el in d.find_elements(By.ID, "quote_first_payment_date"):
                if self._element_shown(el):
                    return True
        except Exception:
            pass
        return False

    def _customer_information_visible(self) -> bool:
        """True when the quote Customer Info step is on screen (not PrivateCompany2 login)."""
        d = getattr(self, "driver", None)
        if d is None:
            return False
        if self._on_login_page():
            return False
        for el_id in (
            "quote_customer_attributes_user_attributes_email",
            "quote_customer_attributes_cell_number",
            "customer-information-next-btn",
        ):
            try:
                for el in d.find_elements(By.ID, el_id):
                    if self._element_shown(el):
                        return True
            except Exception:
                continue
        return False

    def _contact_step_advanced(self) -> bool:
        """Past Customer Info: payment schedule, payment controls, or Protection Information."""
        if self._payment_schedule_controls_present() or self._payment_step_controls_present():
            return True
        if self._has_protection_information():
            return True
        if self._customer_information_visible():
            return False
        return True

    def _refill_contact_fields_for_recovery(self, row) -> str:
        """Re-type cell + email on Customer Info after a FS-B39 page refresh."""
        d = self.driver
        cell = only_digits(row.get("Cell Phone", ""))
        csv_email = str(row.get("Email", "") or "").strip()
        used = csv_email if csv_email else self._generate_custom_email(row)
        with self._guard_lock:
            try:
                cell_el = self.wait_present(By.ID, "quote_customer_attributes_cell_number", timeout=20)
                cell_el.clear()
                cell_el.send_keys(cell)
            except Exception as e:
                self.log(f"FS-B39: cell refill issue: {e}")
            self._force_set_email(used)
            try:
                lbl = d.find_element(By.XPATH, "//label[@for='paper_statement_false']")
                robust_click(d, lbl)
            except Exception:
                pass
            try:
                next_btn = self.wait_clickable(By.ID, "customer-information-next-btn", timeout=12)
                robust_click(d, next_btn)
            except Exception as e:
                self.log(f"FS-B39: Customer Info Next after refill: {e}")
        _pause(1.0)
        return used

    def _recover_customer_information_stuck(self, row, *, allow_refresh: bool = True) -> None:
        """FS-B39: modals, re-Next, one refresh, then protections_incomplete for QoL-N25."""
        self.log("FS-B39: Customer Info did not advance — starting contact recovery")
        for _ in range(CONTACT_RECOVERY_MODAL_ROUNDS):
            self.check_abort()
            if self._contact_step_advanced():
                self.log("FS-B39: contact step advanced after modal/Next recovery")
                return
            try:
                self._handle_existing_customer_modal(from_watcher=False)
            except ConversionFailure:
                raise
            except Exception as e:
                self.log(f"FS-B39: duplicate modal handling: {e}")
            self._wait_and_handle_cell_phone_authorization(timeout=8)
            self._click_customer_info_next_if_present()
            _pause(1.0)

        if allow_refresh and not getattr(self, "_contact_refresh_used", False):
            self._contact_refresh_used = True
            self.log("FS-B39: refreshing quote page and re-filling contact")
            try:
                self.driver.refresh()
                self._wait_page_ready(timeout=30)
            except Exception as e:
                self.log(f"FS-B39: refresh issue: {e}")
            self._refill_contact_fields_for_recovery(row)
            if self.mode != "auto":
                self._wait_and_handle_cell_phone_authorization(timeout=8)
            if self._contact_step_advanced():
                self.log("FS-B39: contact step advanced after refresh")
                return

        self._fail_conversion(
            "protections_incomplete",
            "Customer Information still visible after FS-B39 contact recovery (modals, re-Next, refresh)",
        )

    def _ensure_protection_information_cleared(
        self, row, log_prefix: str = ""
    ) -> tuple[bool, str]:
        """Poll for Protection Information, fill Producer Code when needed, advance to payment schedule."""
        note = ""
        advanced = False
        producer_entered = False
        prefix = log_prefix or "ProtectionInfo: "
        deadline = time.monotonic() + PROTECTION_INFO_CLEAR_MAX_SEC
        consecutive_next_fails = 0
        while time.monotonic() < deadline:
            self.check_abort()
            try:
                if self._payment_schedule_controls_present() or self._payment_step_controls_present():
                    if advanced:
                        self.log(f"{prefix}Payment schedule visible — Protection Information cleared")
                    return True, note
                if (
                    self._customer_information_visible()
                    and not self._has_protection_information()
                ):
                    self.log(f"{prefix}FS-B39: Customer Info visible during Protection poll — recovering")
                    self._recover_customer_information_stuck(row, allow_refresh=True)
                    consecutive_next_fails = 0
                    producer_entered = False
                    advanced = False
                    continue
                if self._has_protection_information():
                    if not producer_entered:
                        step_note = self._advance_protection_information_page(row, log_prefix=prefix)
                        producer_entered = True
                        consecutive_next_fails = 0
                    else:
                        clicked = self.click_protection_options_next(log_prefix=prefix)
                        step_note = ""
                        if clicked:
                            consecutive_next_fails = 0
                        else:
                            consecutive_next_fails += 1
                            if consecutive_next_fails >= PROTECTION_NEXT_FAIL_RECOVER_THRESHOLD:
                                self.log(
                                    f"{prefix}FS-B39: protection_options_next failed "
                                    f"{consecutive_next_fails}× — contact recovery"
                                )
                                self._recover_customer_information_stuck(row, allow_refresh=True)
                                consecutive_next_fails = 0
                                producer_entered = False
                                advanced = False
                                continue
                    if step_note:
                        note = f"{note}; {step_note}" if note else step_note
                    advanced = True
                    _pause(0.8)
                    continue
                if advanced:
                    _pause(0.4)
                    continue
            except ConversionFailure:
                raise
            except Exception as e:
                self.log(f"{prefix}Protection Information advance issue: {e}")
            _pause(0.4)
        if self._has_protection_information():
            self.log(f"{prefix}Protection Information still visible after poll timeout")
            return False, note
        if not self._payment_schedule_controls_present() and not self._payment_step_controls_present():
            self.log(f"{prefix}Payment schedule never appeared after Protections Next")
            return False, note
        return True, note

    def _hold_protection_next(self):
        """Pause the Protection Information Next watcher while Cost is being filled."""
        bot = self

        class _Guard:
            def __enter__(self):
                bot._pause_protection_next.set()
                return self

            def __exit__(self, *args):
                bot._pause_protection_next.clear()

        return _Guard()

    def _watch_protection_fields_next(self) -> None:
        """Protection Information Next is handled on the main thread after Policy Number entry."""
        while not self._watch_stop.is_set():
            time.sleep(0.8)

    def _watch_credit_inquiry_outdated(self) -> None:
        needle = "The credit inquiry information is outdated. Customer has to approve the credit inquiry again"
        while not self._watch_stop.is_set():
            try:
                body = self.driver.find_element(By.TAG_NAME, "body").text
                if needle.lower() in (body or "").lower():
                    self.log("ALERT: Credit inquiry outdated message detected — logging and skipping this conversion.")
                    self.abort_current.set()
            except Exception:
                pass
            time.sleep(1.0)

    def _watch_skip_address_and_next(self) -> None:
        while not self._watch_stop.is_set():
            try:
                if self._address_verification_issue_present():
                    if self._check_and_click_skip_address_validation():
                        self.log("Watcher (Step1): Ticking 'Skip Address Validation'")
                        self._retry_next_after_skip()
                        self.log("Watcher (Step1): Clicking Next after Skip Address Validation")
            except Exception:
                pass
            time.sleep(1.0)

    def _watch_customer_email_confirm(self) -> None:
        # PROPOSAL: the watcher no longer clicks Yes blindly; it goes through the same guard as the main flow.
        while not self._watch_stop.is_set():
            try:
                self._handle_existing_customer_modal(from_watcher=True)
            except Exception:
                pass
            time.sleep(1.0)

    def _watch_mobile_phone_verification(self) -> None:
        while not self._watch_stop.is_set():
            try:
                if self._cell_phone_auth_modal_open():
                    self.log("Watcher: Cell Phone Authorization modal → Skip Verification + Submit")
                    self._handle_cell_phone_authorization_modal()
            except Exception:
                pass
            time.sleep(1.0)

    # --- auth / navigation ------------------------------------------------

    def _on_login_page(self) -> bool:
        """8.16.19: True when the browser is sitting on the PrivateCompany2 sign-in form (logged out)."""
        try:
            if "/users/sign_in" in (self.driver.current_url or ""):
                return True
            for el in self.driver.find_elements(By.ID, "user_email"):
                try:
                    if el.is_displayed():
                        return True
                except Exception:
                    continue
        except Exception:
            pass
        return False

    def _login_stuck(self, timeout: float) -> bool:
        """Wait up to ``timeout`` s for the browser to leave the sign-in page. True = still on it."""
        end = time.time() + timeout
        while time.time() < end:
            stop = getattr(self, "stop_event", None)
            if stop is not None and stop.is_set():
                return True
            if not self._on_login_page():
                return False
            _pause(1.0)
        return self._on_login_page()

    def sign_in(self, email, password) -> None:
        """8.16.19: one worker logs in at a time, and the login is verified (retried if it
        does not stick). Raises ConversionFailure(privatecompany2_login_failed) if it never sticks."""
        last_err = ""
        for attempt in range(1, PRIVATECOMPANY2_LOGIN_ATTEMPTS + 1):
            with _PRIVATECOMPANY2_LOGIN_LOCK:
                gap = PRIVATECOMPANY2_LOGIN_GAP_SECONDS - (time.time() - _PRIVATECOMPANY2_LAST_LOGIN_AT[0])
                if gap > 0:
                    time.sleep(gap)
                try:
                    safe_get(self.driver, PRIVATECOMPANY2_SIGNIN_URL, log=self.log)
                    if not self._on_login_page():
                        # PrivateCompany2 sent us straight past the form: session already live.
                        self.log("PrivateCompany2 session already signed in.")
                        return
                    email_el = self.wait_present(By.ID, "user_email", timeout=40)
                    email_el.clear()
                    email_el.send_keys(email)
                    pw_el = self.driver.find_element(By.ID, "user_password")
                    pw_el.clear()
                    pw_el.send_keys(password)
                    self.driver.find_element(
                        By.CSS_SELECTOR, "input[type='submit'][value='SIGN IN']"
                    ).click()
                    self.log("Waiting for login to complete…")
                    stuck = self._login_stuck(PRIVATECOMPANY2_LOGIN_VERIFY_SECONDS)
                finally:
                    _PRIVATECOMPANY2_LAST_LOGIN_AT[0] = time.time()
            if not stuck:
                self.log(f"PrivateCompany2 login confirmed (attempt {attempt}).")
                return
            stop = getattr(self, "stop_event", None)
            if stop is not None and stop.is_set():
                raise RuntimeError("Stopped by operator.")
            diag = self._collect_privatecompany2_diagnostics("login") if hasattr(self, "_collect_privatecompany2_diagnostics") else []
            last_err = (diag[0] if diag else "still on the PrivateCompany2 sign-in page")
            self.log(f"PrivateCompany2 login did not stick (attempt {attempt}/{PRIVATECOMPANY2_LOGIN_ATTEMPTS}): {last_err}")
            _pause(3.0 * attempt)
        raise ConversionFailure(
            PRIVATECOMPANY2_LOGIN_FAILED_ERROR_TYPE,
            f"PrivateCompany2 login failed after {PRIVATECOMPANY2_LOGIN_ATTEMPTS} tries: {last_err}",
        )

    def _relogin_if_logged_out(self, where: str) -> bool:
        """If the browser is on the sign-in page, sign back in. True = re-logged in."""
        if not self._on_login_page():
            return False
        creds = getattr(self, "creds", None)
        if not creds:
            raise ConversionFailure(
                PRIVATECOMPANY2_LOGGED_OUT_ERROR_TYPE,
                f"PrivateCompany2 session logged out ({where}) and no saved login to sign back in",
            )
        self.log(f"PrivateCompany2 session logged out ({where}) — signing back in and retrying this quote.")
        email, password = creds
        self.sign_in(email, password)
        return True

    def start_new_quote(self) -> None:
        url = quote_url_for(self.mode, getattr(self, "dealer_slug", "") or resolve_dealer_slug())
        for attempt in range(2):
            safe_get(self.driver, url, log=self.log)
            if attempt == 0 and self._relogin_if_logged_out("opening new quote"):
                continue
            try:
                self.wait_present(By.ID, "quote_customer_attributes_first_name", timeout=40)
                break
            except TimeoutException:
                if attempt == 0 and self._relogin_if_logged_out("waiting for Step 1"):
                    continue
                if self._on_login_page():
                    raise ConversionFailure(
                        PRIVATECOMPANY2_LOGGED_OUT_ERROR_TYPE,
                        "PrivateCompany2 sent this worker back to the sign-in page after re-login",
                    )
                raise
        _pause(2.0)
        if self._has_protection_information():
            self.click_protection_options_next(log_prefix="start_new_quote: ")

    # --- email helpers ----------------------------------------------------

    def _generate_custom_email(self, row) -> str:
        """Fallback email when CSV Email is blank or rejected."""
        cell = only_digits(row.get("Cell Phone", ""))
        if self.mode == "auto":
            return f"{cell}@example.net" if cell else "noreply@example.net"
        return f"{cell}@example.com" if cell else "noreply@example.com"

    def _force_set_email(self, email_value: str) -> bool:
        d = self.driver
        try:
            email_field = self.wait_visible(By.ID, "quote_customer_attributes_user_attributes_email", timeout=8)
        except Exception as e:
            self.log(f"Email field not visible for update: {e}")
            try:
                email_field = self.wait_present(By.ID, "quote_customer_attributes_user_attributes_email", timeout=5)
            except Exception as e2:
                self.log(f"Email field not present for update: {e2}")
                return False
        try:
            d.execute_script("arguments[0].scrollIntoView({block:'center'});", email_field)
            set_input_exact(email_field, email_value, d)
            _pause(0.6)
            current = (email_field.get_attribute("value") or "").strip().lower()
            if current == email_value.lower():
                self.log(f"Email set (verify): {email_value}")
                return True
            d.execute_script(
                """
              arguments[0].value = arguments[1];
              arguments[0].dispatchEvent(new Event('input', {bubbles:true}));
              arguments[0].dispatchEvent(new Event('change', {bubbles:true}));
              arguments[0].blur();
            """,
                email_field,
                email_value,
            )
            _pause(0.4)
            current = (email_field.get_attribute("value") or "").strip().lower()
            if current == email_value.lower():
                self.log(f"Email set (JS verify): {email_value}")
                return True
            d.execute_script(
                """
              var el = document.getElementById('quote_customer_attributes_user_attributes_email');
              if (el) {
                el.value = arguments[0];
                el.dispatchEvent(new Event('input', {bubbles:true}));
                el.dispatchEvent(new Event('change', {bubbles:true}));
                el.blur();
              }
            """,
                email_value,
            )
            self.log(f"Email set (DOM verify): {email_value}")
            return True
        except Exception as e:
            self.log(f"Email JS set failed: {e}")
            return False

    def _check_email_error(self) -> bool:
        """True when PrivateCompany2 rejects the email (field class or 'Email is invalid' list)."""
        d = self.driver
        try:
            email_field = d.find_element(By.ID, "quote_customer_attributes_user_attributes_email")
            classes = (email_field.get_attribute("class") or "").lower()
            if "error" in classes or "invalid" in classes:
                return True
            try:
                container = email_field.find_element(By.XPATH, "./ancestor::div[contains(@class,'field')]")
                for err in container.find_elements(By.XPATH, ".//div[contains(@class,'field_errors')]"):
                    if err.is_displayed() and err.text.strip():
                        return True
            except Exception:
                pass
        except Exception:
            pass
        # Finalize Customer Info errors look like:
        # <ul class="invalid"><li>User.email invalid email address</li><li>Email is invalid</li></ul>
        try:
            for ul in d.find_elements(By.CSS_SELECTOR, "#customer-information ul.invalid, .part.customer-information ul.invalid, ul.invalid"):
                try:
                    if not ul.is_displayed():
                        continue
                except Exception:
                    continue
                text = (ul.text or "").strip().lower()
                if not text:
                    continue
                if ("email" in text and "invalid" in text) or "invalid email" in text:
                    return True
        except Exception:
            pass
        return False

    # --- AUTO: fill vehicle -----------------------------------------------

    def _fill_secondary_unit(
        self,
        designator: str | None,
        number: str | None,
        *,
        source: str,
        raw_fallback: str = "",
    ) -> None:
        """Set PrivateCompany2 secondary_unit_designators + address_2_number (FS-B18)."""
        d = self.driver
        if _apt_designator_valid(designator) and number:
            try:
                Select(d.find_element(By.ID, "secondary_unit_designators")).select_by_visible_text(
                    designator
                )
                _pause(0.2)
                addr2 = d.find_element(By.ID, "address_2_number")
                addr2.clear()
                type_text(addr2, number)
                _pause(0.2)
                self.log(f"Apt/unit: {designator} + {number} (from {source})")
                return
            except Exception as exc:
                self.log(
                    f"Apt/unit warning — could not set {designator} + {number} "
                    f"(from {source}): {exc}"
                )
                return
        if raw_fallback:
            try:
                d.find_element(By.ID, "hidden-address-line-2").send_keys(raw_fallback)
                _pause(0.2)
                self.log(f"Apt/unit fallback hidden line: {raw_fallback!r}")
            except Exception as exc:
                self.log(f"Apt/unit fallback warning: {exc}")

    def _reset_region_city_state(self) -> None:
        self._region_city_candidates = []
        self._region_city_index = 0
        self._region_city_retry_note = ""
        self._city_retry_count = 0
        self._city_requery_done = False

    def _set_customer_state(self, row) -> None:
        """8.16.10: PrivateCompany2's State select is hidden (Selenium select raised
        ElementNotInteractable and was silently skipped). Set it via JS and call
        this BEFORE typing the ZIP so /lookup_zip gets the CSV state."""
        d = self.driver
        st = str(row.get("State", "TX") or "TX").strip().upper() or "TX"
        try:
            d.execute_script(
                "var e=document.getElementById('quote_customer_attributes_state');"
                "if(e){e.value=arguments[0];}",
                st,
            )
        except Exception:
            pass

    _REGION_OPTIONS_JS = (
        "var s=document.getElementById('region_select');"
        "if(!s){return null;}"
        "var c=document.getElementById('quote_customer_attributes_city');"
        "return {value:s.value, city:c?c.value:'',"
        " options:Array.from(s.options).map(function(o){return [o.value,o.text];})};"
    )

    def _region_snapshot(self) -> dict | None:
        try:
            return self.driver.execute_script("return (function(){" + self._REGION_OPTIONS_JS + "})();")
        except Exception:
            return None

    def _city_field_value(self) -> str:
        snap = self._region_snapshot() or {}
        return str(snap.get("city") or "").strip()

    def _requery_city_for(self, target_city: str) -> str:
        """Pick the city to send to PrivateCompany2's /lookup_zip: CSV city, or the
        zippopotam city for this ZIP when the CSV city clearly differs."""
        csv_city = str(target_city or "").strip()
        zip_city = ""
        try:
            zip_city = _lookup_city_from_zip(self._city_zip_value or "")
        except Exception:
            zip_city = ""
        if zip_city and (not csv_city or _region_option_matches_city(zip_city, csv_city)):
            return zip_city  # same city, proper casing
        if zip_city and csv_city:
            self.log(
                f"City re-query: CSV city '{csv_city}' does not match zip "
                f"{self._city_zip_value} ('{zip_city}') - using '{zip_city}'"
            )
            return zip_city
        return csv_city.title() if csv_city.isupper() else csv_city

    def _requery_region_with_city(self, target_city: str, state: str = "") -> bool:
        """8.16.10 root-cause fix. PrivateCompany2's /lookup_zip has no city name for some
        ZIP codes of other states and then echoes the
        `city` query param, which its JS takes from the hidden
        #quote_customer_attributes_city. People get it filled by the Google
        address autocomplete; the bot typed the ZIP with it empty, so every
        option came back ', Linn, IA' with value ''. Fill hidden city/state and
        re-fire the ZIP change so PrivateCompany2 rebuilds the list with real names."""
        if getattr(self, "_city_requery_done", False):
            return False
        self._city_requery_done = True
        city = self._requery_city_for(target_city)
        if not city:
            return False
        st = str(state or getattr(self, "_city_state_value", "") or "").strip().upper()
        try:
            self.driver.execute_script(
                """
                var city=arguments[0], st=arguments[1];
                var c=document.getElementById('quote_customer_attributes_city');
                var s=document.getElementById('quote_customer_attributes_state');
                var z=document.getElementById('quote_customer_attributes_postal_code');
                if(c){c.value=city;}
                if(s && st){s.value=st;}
                if(window.jQuery && z){window.jQuery(z).trigger('change');}
                else if(z){z.dispatchEvent(new Event('change',{bubbles:true}));}
                """,
                city,
                st,
            )
            self.log(f"City re-query: re-ran PrivateCompany2 ZIP lookup for {self._city_zip_value} with city '{city}' (state {st or '?'})")
            return True
        except Exception as exc:
            self.log(f"City re-query issue: {exc}")
            return False

    def _save_city_dropdown_html(self, tag: str = "city") -> str:
        runs_dir = getattr(self, "runs_dir", None)
        if not runs_dir or not getattr(self, "driver", None):
            return ""
        try:
            html = self.driver.execute_script(
                "var s=document.getElementById('region_select');"
                "var c=document.getElementById('quote_customer_attributes_city');"
                "var t=document.getElementById('quote_customer_attributes_state');"
                "return (s&&s.parentElement?s.parentElement.outerHTML:'(no region_select)')"
                "+'\\n<!-- city='+(c?c.value:'')+' state='+(t?t.value:'')+' -->';"
            )
            safe_zip = re.sub(r"[^\w.-]+", "_", str(self._city_zip_value or "zip"))[:12]
            path = os.path.join(runs_dir, f"city_dropdown_{safe_zip}_{time.strftime('%H%M%S')}_{tag}.html")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(str(html or ""))
            self.log(f"City dropdown HTML saved: {path}")
            return path
        except Exception as exc:
            self.log(f"City dropdown HTML save issue: {exc}")
            return ""

    def _all_region_city_options(self) -> list[str]:
        try:
            el = self.driver.find_element(By.ID, "region_select")
            if not el.is_displayed():
                return []
            sel = Select(el)
            return [
                o.text.strip()
                for o in sel.options
                if o.text and not _region_option_is_placeholder(o.text.strip())
            ]
        except Exception:
            return []

    def _select_city_and_store_candidates(self, target_city: str, wait_seconds: float = 8.0) -> str | None:
        d = self.driver
        target = str(target_city or "").strip()
        live_retry = bool(getattr(self, "_city_live_retry", False))
        if live_retry:
            wait_seconds = max(wait_seconds, 20.0)
        end = time.time() + wait_seconds
        last_sig = None
        stable_reads = 0
        while time.time() < end:
            self.check_abort()
            try:
                el = d.find_element(By.ID, "region_select")
                if el.is_displayed():
                    snap = self._region_snapshot() or {}
                    raw = [(str(v or ""), str(t or "").strip()) for v, t in (snap.get("options") or [])]
                    real = [t for v, t in raw if t and not _norm_city(t) in ("select city", "choose", "select")]
                    all_options = [t for t in real if not _region_option_is_placeholder(t)]
                    if not real:
                        # PrivateCompany2 fills the zip's cities after a delay; only "Select City" so far.
                        _pause(0.5)
                        continue
                    if not all_options:
                        # 8.16.10: options arrived but every city name is blank.
                        if self._requery_region_with_city(target):
                            last_sig, stable_reads = None, 0
                            _pause(1.5)
                            continue
                        _pause(0.5)
                        continue
                    # 8.16.10: wait until the list stops changing (2 identical reads).
                    sig = tuple(raw)
                    if sig != last_sig:
                        last_sig, stable_reads = sig, 0
                        _pause(0.4)
                        continue
                    stable_reads += 1
                    # PrivateCompany2 auto-selects when the hidden city matches a returned row.
                    cur_val = str(snap.get("value") or "")
                    cur_city = str(snap.get("city") or "").strip()
                    if cur_val and cur_val != "na" and cur_city and _region_option_matches_city(cur_city, target or cur_city):
                        chosen = next((t for v, t in raw if v == cur_val and t), cur_city)
                        self._region_city_candidates = [o for o in all_options if _region_option_matches_city(o, target)] or [chosen]
                        self._region_city_index = 0
                        self._city_match_kind = "exact"
                        self.log(f"City chosen via select: {chosen} (PrivateCompany2 auto-selected; city field '{cur_city}')")
                        return chosen
                    matches = list_region_city_matches_from_options(all_options, target)
                    if live_retry and all_options:
                        self._region_city_candidates = matches or all_options
                    else:
                        self._region_city_candidates = matches
                    self._region_city_index = 0
                    if matches:
                        select_region_city_option(el, matches[0], d)
                        self._city_match_kind = _match_kind_for_city_option(matches[0], target)
                        _pause(0.3)
                        filled = self._city_field_value()
                        self.log(
                            f"City chosen via select: {matches[0]} ({len(matches)} candidate(s)); "
                            f"city field '{filled}'"
                        )
                        if not filled and self._requery_region_with_city(target):
                            last_sig, stable_reads = None, 0
                            _pause(1.5)
                            continue
                        return matches[0]
                    if target and not getattr(self, "_city_requery_done", False):
                        # CSV city not in PrivateCompany2's list: ask PrivateCompany2 once with the CSV/zip city
                        # before falling back to another city for this zip.
                        if self._requery_region_with_city(target):
                            last_sig, stable_reads = None, 0
                            _pause(1.5)
                            continue
                    if live_retry and all_options:
                        chosen = all_options[0]
                        select_region_city_option(el, chosen, d)
                        self._city_match_kind = "live_retry_fallback"
                        self.log(
                            f"QoL-N23: live retry using first region option: {chosen}"
                        )
                        return chosen
                    chosen = select_first_nonempty_option(el)
                    if chosen:
                        _dispatch_change_and_blur(d, el)
                        self._region_city_candidates = [
                            o for o in all_options if o != chosen
                        ]
                        self._region_city_candidates.insert(0, chosen)
                        self._city_match_kind = "fallback"
                        self.log(
                            f"City chosen via select (fallback): {chosen} — CSV city "
                            f"'{target}' not listed for this zip"
                        )
                        return chosen
                    self._region_city_candidates = []
                    self._city_match_kind = "empty"
                    return None
            except Exception:
                pass
            try:
                city_input = d.find_element(By.ID, "quote_customer_attributes_city")
                if city_input.is_displayed():
                    set_input_exact(city_input, target, d)
                    self._region_city_candidates = [target] if target else []
                    self._region_city_index = 0
                    self._city_match_kind = "text_input"
                    self.log(f"City set via text input: {target}")
                    return target
            except Exception as e:
                self.log(f"City text-input fallback failed: {e}")
            _pause(1.0)
        self._region_city_candidates = []
        self._city_match_kind = "empty"
        return None

    def fill_customer_vehicle(self, row) -> None:
        d = self.driver
        for field_id, label in (
            ("quote_customer_attributes_ssn", "SSN"),
            ("quote_customer_attributes_date_of_birth", "DOB"),
        ):
            try:
                el = d.find_element(By.ID, field_id)
                if el.is_displayed():
                    d.execute_script("arguments[0].value = '';", el)
                    _pause(0.2)
                    self.log(f"Ensured {label} field is empty")
            except Exception as e:
                self.log(f"Note: Could not clear {label} field (non-critical): {e}")

        type_text(
            d.find_element(By.ID, "quote_customer_attributes_first_name"),
            normalize_customer_first_name(row.get("Customer First Name", "")),
        )
        type_text(d.find_element(By.ID, "quote_customer_attributes_last_name"), str(row.get("Customer Last Name", "")).strip())
        street_line = street_address_line1(row)
        raw_address = str(row.get("Address", "") or "").strip()
        if street_line != raw_address:
            self.log(f"Address line 1 (apt stripped): {raw_address!r} → {street_line!r}")
        type_text(d.find_element(By.ID, "quote_customer_attributes_address_1"), street_line)

        designator, number, apt_source = resolve_apt_parts(row)
        apt_raw = cell_or_blank(row_get_ci(row, *APT_COLUMN_HEADERS))
        raw_fallback = apt_raw if apt_source == "none" and apt_raw else ""
        self._fill_secondary_unit(
            designator,
            number,
            source=apt_source,
            raw_fallback=raw_fallback,
        )

        raw_zip = row.get("Customer Zip Code", "")
        normalized_zip = normalize_us_zip(raw_zip)
        self._city_csv_value = str(row.get("City", "") or "").strip()
        self._city_zip_value = normalized_zip
        self._city_state_value = str(row.get("State", "") or "").strip().upper()
        # 8.16.10: hidden State set BEFORE the ZIP so PrivateCompany2's lookup sees it.
        self._set_customer_state(row)
        zip_field = d.find_element(By.ID, "quote_customer_attributes_postal_code")
        type_text(zip_field, normalized_zip)
        d.execute_script("arguments[0].blur();", zip_field)
        d.execute_script("document.activeElement && document.activeElement.blur(); document.body.click();")
        _pause(3.0)

        chosen = self._select_city_and_store_candidates(self._city_csv_value, wait_seconds=8.0)
        self._city_selected = str(chosen or self._city_csv_value)
        _pause(1.0)

        try:
            vin_el = d.find_element(By.ID, "quote_vehicle_attributes_vin")
            vin = str(row.get("VIN", "")).strip().upper()
            type_text(vin_el, vin[:17])
            _pause(0.8)
        except Exception:
            self.log("VIN input not found — verify page.")
            raise

        try:
            mil = d.find_element(By.ID, "quote_vehicle_attributes_mileage")
            type_text(mil, only_digits(row.get("Mileage", "")))
        except Exception:
            self.log("Mileage input not found — verify page.")
            raise

        try:
            target = str(row.get("Unit Type", "Automobile") or "Automobile").strip() or "Automobile"
            pick_from_dropdown_by_text_like(
                d.find_element(By.ID, "quote_vehicle_attributes_unit_type"),
                target,
                fallbacks=("Automobile",),
            )
            _pause(0.8)
        except Exception:
            pass

    # --- HOME: fill property ----------------------------------------------

    def fill_customer_and_property(self, row) -> None:
        self.check_abort()
        d = self.driver
        type_text(
            d.find_element(By.ID, "quote_customer_attributes_first_name"),
            normalize_customer_first_name(row.get("Customer First Name", "")),
        )
        type_text(d.find_element(By.ID, "quote_customer_attributes_last_name"), str(row.get("Customer Last Name", "")).strip())
        street_line = street_address_line1(row)
        raw_address = str(row.get("Address", "") or "").strip()
        if street_line != raw_address:
            self.log(f"Address line 1 (apt stripped): {raw_address!r} → {street_line!r}")
        type_text(d.find_element(By.ID, "quote_customer_attributes_address_1"), street_line)

        designator, number, apt_source = resolve_apt_parts(row)
        self._fill_secondary_unit(designator, number, source=apt_source)

        zip_field = d.find_element(By.ID, "quote_customer_attributes_postal_code")
        zip_value = normalize_us_zip(row.get("Customer Zip Code", ""))
        self._city_csv_value = str(row.get("City", "") or "").strip()
        self._city_zip_value = zip_value
        self._city_state_value = str(row.get("State", "") or "").strip().upper()
        self._city_selected = ""
        self._city_match_kind = ""
        # 8.16.10: hidden State set BEFORE the ZIP so PrivateCompany2's lookup sees it.
        self._set_customer_state(row)
        type_text(zip_field, zip_value)
        d.execute_script("arguments[0].blur();", zip_field)
        d.execute_script("document.activeElement && document.activeElement.blur(); document.body.click();")
        time.sleep(3)

        chosen = self._select_city_and_store_candidates(self._city_csv_value, wait_seconds=20.0)
        self._city_selected = str(chosen or self._city_csv_value)
        if chosen:
            self.log(f"Selected city: {chosen} ({self._city_match_kind})")
        _pause(1.0)

        try:
            # Original always selected house_type value 'home'
            Select(d.find_element(By.ID, "quote_house_attributes_house_type")).select_by_value("home")
            _pause(0.5)
        except Exception as e:
            self.log(f"Property type select issue: {e}")

        for field_id, col in (
            ("quote_house_attributes_number_of_bedrooms", "Number of Bedrooms"),
            ("quote_house_attributes_number_of_bathrooms", "Number of Bathrooms"),
            ("quote_house_attributes_square_footage", "Square Footage"),
            ("quote_house_attributes_year", "Year of Construction"),
        ):
            try:
                el = d.find_element(By.ID, field_id)
                type_text(el, str(row.get(col, "")).strip())
            except Exception as e:
                self.log(f"{col} issue: {e}")

    # --- step1 next / address / VIN ---------------------------------------

    def _is_reveal_modal_open(self, modal) -> bool:
        """Foundation reveal modals stay in the DOM; only treat as open when visible."""
        try:
            classes = (modal.get_attribute("class") or "").lower()
            if "open" in classes.split():
                return True
            style = (modal.get_attribute("style") or "").replace(" ", "").lower()
            if "display:none" in style or "visibility:hidden" in style:
                return False
            return bool(modal.is_displayed())
        except Exception:
            return False

    def _check_vin_already_exists_error(self) -> bool:
        """True only when PrivateCompany2 actively shows a VIN-already-exists warning (not just hidden HTML)."""
        d = self.driver
        # Dedicated VIN warning modal (always in page HTML when closed — require truly open)
        try:
            modal = d.find_elements(By.ID, "modal-vin-warning")
            for m in modal:
                if not self._is_reveal_modal_open(m):
                    continue
                self.log("VIN already exists: modal-vin-warning is OPEN")
                try:
                    ok = m.find_elements(By.CSS_SELECTOR, "button.cancel-modal, button.orange-btn")
                    for b in ok:
                        if b.is_displayed():
                            robust_click(d, b)
                            break
                except Exception:
                    pass
                return True
        except Exception:
            pass

        # PrivateCompany1 red alert under the VIN field (must actually be displayed)
        try:
            alert = d.find_element(By.ID, "vin-alert")
            style = (alert.get_attribute("style") or "").replace(" ", "").lower()
            visible = False
            try:
                visible = alert.is_displayed()
            except Exception:
                visible = False
            if "display:none" in style:
                visible = False
            if visible and "already exists" in (alert.text or "").lower():
                self.log(f"VIN already exists: {alert.text.strip()[:160]}")
                return True
        except Exception:
            pass

        # Field errors near the VIN input only (avoid matching hidden modal copy elsewhere)
        try:
            vin = d.find_element(By.ID, "quote_vehicle_attributes_vin")
            container = vin.find_element(By.XPATH, "./ancestor::div[contains(@class,'field')][1]")
            for err in container.find_elements(By.XPATH, ".//*[contains(@class,'field_errors') or contains(@class,'error')]"):
                if not err.is_displayed():
                    continue
                text = (err.text or "").lower()
                if "already exists" in text or ("vin" in text and "exist" in text):
                    self.log(f"VIN already exists: {err.text.strip()[:160]}")
                    return True
        except Exception:
            pass
        return False

    def _protections_ready(self) -> bool:
        try:
            els = self.driver.find_elements(By.CSS_SELECTOR, "select.combox.label-select")
            return any(e.is_displayed() for e in els)
        except Exception:
            return False

    def step1_next(self) -> None:
        """Click Next on start-application once; handle customer modal immediately after."""
        d = self.driver
        self._ensure_credit_score_authorized()
        try:
            nxt = self.wait_clickable(By.ID, "check-customer-existence", timeout=25)
            robust_click(d, nxt)
        except Exception as e:
            self.log(f"Step-1 NEXT click issue: {e}")
            try:
                nxt = self.wait_clickable(By.ID, "submit-start-application", timeout=10)
                robust_click(d, nxt)
            except Exception as e2:
                raise RuntimeError(f"Could not click Step-1 Next: {e2}") from e2

        _pause(1.5)
        self._handle_existing_customer_modal()

    def _ensure_credit_score_authorized(self) -> bool:
        """Check the credit-authorization disclosure (Foundation custom checkbox). Auto + Home Step 1."""
        d = self.driver
        checkbox_id = "quote_credit_score_authorized"
        try:
            boxes = d.find_elements(By.ID, checkbox_id)
            if not boxes:
                return False
            checkbox = boxes[0]
            if checkbox.is_selected():
                self.log("Credit authorization already checked")
                return True
        except Exception:
            checkbox = None

        strategies = [
            f"//label[@for='{checkbox_id}']//span[@class='checkbox' and @tabindex='0']",
            f"//label[@for='{checkbox_id}']//span[contains(@class,'checkbox')]",
            f"//label[@for='{checkbox_id}']",
            "//label[contains(., 'approved the use of their personal information')]//span[contains(@class,'checkbox')]",
            "//label[contains(., 'credit report')]//span[@class='checkbox' and @tabindex='0']",
        ]
        for xp in strategies:
            try:
                for el in d.find_elements(By.XPATH, xp):
                    if not el.is_displayed():
                        continue
                    d.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                    robust_click(d, el)
                    _pause(0.5)
                    try:
                        checkbox = d.find_element(By.ID, checkbox_id)
                        if checkbox.is_selected():
                            self.log("✓ Checked: credit score / consumer authorization")
                            return True
                    except Exception:
                        pass
            except Exception:
                continue

        # JS force-check last resort
        try:
            checkbox = d.find_element(By.ID, checkbox_id)
            d.execute_script(
                "arguments[0].checked = true;"
                "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));"
                "arguments[0].dispatchEvent(new Event('click', {bubbles: true}));",
                checkbox,
            )
            try:
                span = d.find_element(
                    By.XPATH,
                    f"//label[@for='{checkbox_id}']//span[@class='checkbox' and @tabindex='0']",
                )
                robust_click(d, span)
            except Exception:
                pass
            _pause(0.4)
            if checkbox.is_selected():
                self.log("✓ Checked: credit score / consumer authorization (via JavaScript)")
                return True
        except Exception as e:
            self.log(f"⚠ Could not check credit authorization checkbox: {e}")
        self.log("⚠ Credit authorization checkbox still unchecked after all strategies")
        return False

    def handle_address_verification_if_needed(self) -> bool:
        """If address verification banner is present, check Skip Address Validation and Next again.

        Returns True if an address issue was handled (or already present and handled).
        """
        if not self._address_verification_issue_present():
            return False
        self.log("Address validation issue detected → enabling Skip Address Validation.")
        if self._check_and_click_skip_address_validation():
            self._retry_next_after_skip()
            return True
        self.log("⚠ Failed to check Skip Address Validation, but continuing...")
        return True

    def _log_and_mark_failure(self, msg: str) -> None:
        try:
            url = self.driver.current_url
            self.log(f"FAIL CONDITION: {msg} | URL: {url}")
        except Exception:
            self.log(f"FAIL CONDITION: {msg}")

    def _clip_diag(self, text: str, max_len: int = 200) -> str:
        t = " ".join((text or "").split())
        if len(t) <= max_len:
            return t
        return t[: max_len - 1] + "…"

    def _fail_conversion(
        self,
        error_type: str,
        error_message: str,
        *,
        payment_stage: str = "",
        primary_failure: str = "",
    ) -> None:
        self._log_and_mark_failure(f"{error_type}: {error_message}")
        raise ConversionFailure(
            error_type,
            error_message,
            payment_stage=payment_stage,
            primary_failure=primary_failure,
        )

    def _fail_protections_incomplete(self, row: dict, detail: str) -> None:
        """FS-B27: Auto mileage over 250k → explicit non-rerunnable error, not generic protections."""
        from qol_helpers import (
            MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE,
            PRIVATECOMPANY2_AUTO_MILEAGE_MAX,
            csv_auto_mileage_int,
            format_mileage_over_privatecompany2_message,
        )

        if self.mode == "auto":
            miles = csv_auto_mileage_int(row)
            if miles is not None and miles > PRIVATECOMPANY2_AUTO_MILEAGE_MAX:
                self._fail_conversion(
                    MILEAGE_OVER_PRIVATECOMPANY2_LIMIT_ERROR_TYPE,
                    format_mileage_over_privatecompany2_message(miles),
                )
        self._fail_conversion("protections_incomplete", detail)

    def _collect_privatecompany2_diagnostics(self, context: str = "") -> list[str]:
        """Visible banners, field errors, and invalid lists (verbatim snippets)."""
        d = self.driver
        found: list[str] = []
        seen: set[str] = set()

        def add(text: str) -> None:
            t = self._clip_diag(text, 180)
            if not t or t.lower() in seen:
                return
            seen.add(t.lower())
            found.append(t)

        for sel in ("div.attention", "div.field_errors", "small.error"):
            try:
                for el in d.find_elements(By.CSS_SELECTOR, sel):
                    if el.is_displayed() and (el.text or "").strip():
                        add(el.text.strip())
            except Exception:
                pass
        try:
            for ul in d.find_elements(By.CSS_SELECTOR, "ul.invalid"):
                if not ul.is_displayed():
                    continue
                for li in ul.find_elements(By.TAG_NAME, "li"):
                    if li.is_displayed() and (li.text or "").strip():
                        add(li.text.strip())
        except Exception:
            pass
        if context == "payment":
            try:
                if self._plaid_warning_modal_visible():
                    add("plaid_warning_modal_open")
            except Exception:
                pass
        if context:
            self.log(f"Diagnostics ({context}): {' | '.join(found[:4]) or 'none visible'}")
        return found

    def _duplicate_customer_modal_open(self) -> bool:
        try:
            for m in self.driver.find_elements(By.ID, "modal-found-customer-email"):
                if m.is_displayed():
                    return True
        except Exception:
            pass
        return False

    def _credit_auth_unchecked(self) -> bool:
        try:
            cb = self.driver.find_element(By.ID, "quote_credit_score_authorized")
            return cb.is_displayed() and not cb.is_selected()
        except Exception:
            return False

    def _skip_address_needed_but_unchecked(self) -> bool:
        if not (
            self._address_verification_issue_present()
            or self._address_validation_warning_present()
            or self._skip_address_checkbox_visible()
        ):
            return False
        try:
            cb = self.driver.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
            return cb.is_displayed() and not cb.is_selected()
        except Exception:
            return False

    def _address_banner_text(self) -> str:
        needles = (
            "more information is needed",
            "apartment, suite",
            "Customer Address 1 you entered was found",
        )
        d = self.driver
        try:
            for att in d.find_elements(By.CSS_SELECTOR, "div.attention"):
                if att.is_displayed():
                    text = (att.text or "").strip()
                    if text and any(n in text.lower() for n in needles):
                        return self._clip_diag(text)
        except Exception:
            pass
        for snippet in self._collect_privatecompany2_diagnostics():
            low = snippet.lower()
            if any(n in low for n in needles) or "address" in low:
                return snippet
        return "Address validation blocking Step 1"

    def _classify_step1_blocker(self) -> tuple[str, str]:
        pending = getattr(self, "_pending_dup_failure", None)
        if pending is not None:  # PROPOSAL: popup guard already decided
            return (pending.error_type, pending.error_message)
        if self._duplicate_customer_modal_open():
            return (
                "duplicate_customer",
                "Duplicate customer modal still open — email already on file",
            )
        if self._address_verification_issue_present() or self._address_validation_warning_present():
            if self._skip_address_needed_but_unchecked():
                return (
                    "address_validation",
                    f"Skip Address Validation not applied — {self._address_banner_text()}",
                )
            return ("address_validation", self._address_banner_text())
        if self._credit_auth_unchecked():
            return (
                "credit_auth",
                "Credit authorization checkbox unchecked — Step 1 Next blocked",
            )
        scraped = self._collect_privatecompany2_diagnostics("step1")
        if scraped:
            snippet = scraped[0]
            if self._city_csv_value and _privatecompany2_city_blank_message(snippet):
                zip_hint = self._city_zip_value or "unknown"
                privatecompany2_bit = self._clip_diag(snippet, 80)
                snap = self._region_snapshot() or {}
                opts = [t for _v, t in (snap.get("options") or []) if t][:6]
                self._save_city_dropdown_html("city_not_set")
                return (
                    CITY_NOT_SET_ERROR_TYPE,
                    f"PrivateCompany2 City not set for zip {zip_hint} (CSV city '{self._city_csv_value}'; "
                    f"PrivateCompany2 options: {opts}) ({privatecompany2_bit})",
                )
            return ("step1_field_error", snippet)
        return (
            "step1_unknown",
            "Protection dropdown never appeared; no visible PrivateCompany2 error",
        )

    def _format_timeout_failure(self, exc: TimeoutException, row: dict | None = None) -> tuple[str, str]:
        wait_sel = getattr(self, "_last_wait_context", "") or "page element"
        wait_sec = getattr(self, "_last_wait_timeout", 25)
        prot_step = getattr(self, "_last_protection_step", "") or ""
        wait_low = wait_sel.lower()

        if self._on_login_page():
            # 8.16.19: the real cause is a lost PrivateCompany2 session, not a slow page.
            return (
                PRIVATECOMPANY2_LOGGED_OUT_ERROR_TYPE,
                f"PrivateCompany2 session logged out — worker was on the sign-in page while waiting {wait_sec}s",
            )
        if "special-terms" in wait_low or "label-select" in wait_low:
            err_type = "protections_timeout"
            wait_label = "protections dropdown"
        elif "quote_first_payment_date" in wait_low or wait_sel == "quote_term":
            err_type = "payment_timeout"
            wait_label = "payment schedule or loan term"
        elif "quote_customer" in wait_low or "region_select" in wait_low:
            err_type = "step1_timeout"
            wait_label = "Step 1 field"
        elif prot_step or "combox" in wait_low or "coverage" in wait_low:
            err_type = "protections_timeout"
            wait_label = "protections step"
        else:
            err_type = "timeout"
            wait_label = wait_sel

        parts = [f"Timed out after {wait_sec}s waiting for {wait_label}"]
        if self.mode == "auto" and row is not None:
            term_m = re.search(r"\d+", str(row.get("Term", "")).strip())
            if term_m:
                parts.append(f"Auto CSV Term {term_m.group(0)}")
        if prot_step:
            parts.append(f"last OK: {prot_step}")
        raw = _strip_chromedriver_stacktrace(str(exc))
        if raw and raw != "Page element wait timed out" and "timed out" not in raw.lower():
            parts.append(raw)
        msg = parts[0]
        if len(parts) > 1:
            msg += " (" + "; ".join(parts[1:]) + ")"
        return err_type, msg

    def _mark_protection_step(self, step: str) -> None:
        self._last_protection_step = step

    def _protections_blocking_signals(self) -> list[str]:
        d = self.driver
        signals: list[str] = []
        try:
            for el in d.find_elements(
                By.XPATH,
                "//div[contains(@class,'price')]//small[contains(@class,'error')]",
            ):
                if el.is_displayed() and (el.text or "").strip():
                    signals.append(self._clip_diag(el.text.strip(), 120))
        except Exception:
            pass
        if self._protections_ready():
            cov = self._read_coverage_dropdown_selection_from_page()
            if cov is not None and not cov:
                signals.append("Coverage dropdown blank")
        signals.extend(self._collect_privatecompany2_diagnostics("protections")[:2])
        return signals

    def _read_coverage_dropdown_selection_from_page(self) -> str | None:
        d = self.driver
        try:
            for sel in d.find_elements(By.CSS_SELECTOR, "select.coverage-names-select"):
                if sel.is_displayed():
                    return self._read_coverage_dropdown_selection(sel)
        except Exception:
            pass
        return None

    def _protections_step_state(self) -> tuple[str, list[str]]:
        last = self._last_protection_step or "none"
        return last, self._protections_blocking_signals()

    def _email_error_text(self) -> str:
        d = self.driver
        try:
            for ul in d.find_elements(
                By.CSS_SELECTOR,
                "#customer-information ul.invalid, .part.customer-information ul.invalid, ul.invalid",
            ):
                if not ul.is_displayed():
                    continue
                parts = [li.text.strip() for li in ul.find_elements(By.TAG_NAME, "li") if li.text.strip()]
                if parts:
                    return self._clip_diag("; ".join(parts))
        except Exception:
            pass
        scraped = self._collect_privatecompany2_diagnostics("email")
        for s in scraped:
            if "email" in s.lower() or "invalid" in s.lower():
                return s
        return "Email is invalid"

    def _click_customer_info_next_if_present(self) -> bool:
        d = self.driver
        try:
            btn = d.find_element(By.ID, "customer-information-next-btn")
            if btn.is_displayed() and btn.is_enabled():
                robust_click(d, btn)
                _pause(0.8)
                return True
        except Exception:
            pass
        return False

    def _recover_payment_blockers(
        self, row, diag: list[str] | None = None
    ) -> tuple[bool, str]:
        """QoL-N25: payment-stage email chain (example.net then example.com) or Next retry."""
        snippets = list(diag) if diag is not None else self._collect_privatecompany2_diagnostics("payment")
        notes: list[str] = []
        recovered = False
        cell = only_digits(row.get("Cell Phone", ""))
        blob = " ".join(snippets).lower()

        if cell and "email" in blob and ("invalid" in blob or "did you mean" in blob):
            current = str(row.get("Email") or "").strip()
            for _ in range(2):
                next_em = next_cell_phone_fallback_email(
                    cell,
                    current_email=current,
                    csv_email=str(row.get("Email") or ""),
                )
                if not next_em or next_em.lower() == current.lower():
                    break
                self.log(f"QoL-N25: payment-stage email recovery → {next_em}")
                if not self._force_set_email(next_em):
                    break
                row["Email"] = next_em
                current = next_em
                self._click_customer_info_next_if_present()
                _pause(1.0)
                notes.append(f"QoL-N25: payment email → {next_em}")
                recovered = True
                blob = " ".join(self._collect_privatecompany2_diagnostics("payment")).lower()
                if "email" not in blob or "invalid" not in blob:
                    break

        if ("ssn" in blob and "blank" in blob) or (
            "date of birth" in blob and ("blank" in blob or "not a valid" in blob)
        ):
            self.log("QoL-N25: SSN/DOB banner on payment — retrying Customer Info Next")
            if self._click_customer_info_next_if_present():
                notes.append("QoL-N25: retried Customer Info Next after SSN/DOB banner")
                recovered = True

        return recovered, "; ".join(notes)

    def _save_failure_screenshot(self, quote_id: str, error_type: str) -> str:
        """QoL-N26: PNG on row FAIL/INCOMPLETE for operator review."""
        runs_dir = getattr(self, "runs_dir", None)
        if not runs_dir or not getattr(self, "driver", None):
            return ""
        safe_qid = re.sub(r"[^\w.-]+", "_", str(quote_id or "unknown").strip())[:40]
        safe_et = re.sub(r"[^\w.-]+", "_", str(error_type or "error").strip())[:40]
        path = os.path.join(runs_dir, f"{safe_qid}_{safe_et}.png")
        try:
            if self.driver.save_screenshot(path):
                self.log(f"Failure screenshot saved: {path}")
                return path
        except Exception as exc:
            self.log(f"Failure screenshot issue: {exc}")
        return ""

    def _append_failure_screenshot_note(self, notes: str, row: dict, error_type: str) -> str:
        qid = str(row_get_ci(row, "Quote ID", "quote_id") or "").strip()
        shot = self._save_failure_screenshot(qid, error_type)
        if not shot:
            return notes
        frag = f"failure_screenshot: {shot}"
        base = str(notes or "").strip()
        return f"{base}; {frag}" if base else frag

    def _home_proactive_address_after_next(self) -> None:
        """Home Step 1: same proactive address skip Auto uses after first Next."""
        d = self.driver
        _pause(1.5)
        if not self._check_chrome_alive():
            raise RuntimeError("Chrome crashed after clicking Next - browser restart needed")
        self._wait_page_ready(timeout=30)
        try:
            checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
            if checkbox.is_displayed() and not checkbox.is_selected():
                self.log("Skip Address Validation checkbox appeared after Next → checking it now")
                if self._check_and_click_skip_address_validation():
                    _pause(0.6)
                    self._retry_next_after_skip()
                    _pause(2.0)
                    if not self._check_chrome_alive():
                        raise RuntimeError(
                            "Chrome crashed after address validation skip - browser restart needed"
                        )
                    self._wait_page_ready(timeout=30)
        except NoSuchElementException:
            pass
        except Exception as e:
            self.log(f"Early address validation check issue (continuing): {e}")

        self._handle_existing_customer_modal()
        _pause(1.0)
        try:
            checkbox_present = False
            try:
                checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
                if checkbox.is_displayed():
                    checkbox_present = True
            except Exception:
                pass
            warning_present = self._address_validation_warning_present()
            if warning_present or checkbox_present:
                self.log("Address validation issue detected → enabling Skip Address Validation.")
                if self._check_and_click_skip_address_validation():
                    _pause(0.6)
                    self._retry_next_after_skip()
                    _pause(2.0)
                    self._wait_page_ready(timeout=30)
                else:
                    self.log("⚠ Failed to check Skip Address Validation, but continuing...")
        except Exception as e:
            self.log(f"Address warning handling error (ignored): {e}")

    def _address_validation_warning_present(self) -> bool:
        """V4 auto: p-based or field_errors address validation warning."""
        d = self.driver
        try:
            p_nodes = d.find_elements(
                By.XPATH,
                "//p[contains(normalize-space(.), "
                "'Customer Address 1 you entered was found but more information is needed')]",
            )
            if any(p.is_displayed() for p in p_nodes):
                return True
            field_errs = d.find_elements(
                By.XPATH,
                "//div[contains(@class,'field_errors')][contains(normalize-space(.), 'more information is needed')]",
            )
            if any(e.is_displayed() for e in field_errs):
                return True
        except Exception:
            pass
        return False

    def _check_vehicle_details_error(self) -> None:
        d = self.driver
        try:
            elems = d.find_elements(
                By.XPATH,
                "//*[contains(normalize-space(),'There was a problem with the vehicle details')]",
            )
            for el in elems:
                if not el.is_displayed():
                    continue
                txt = (el.text or "").strip()
                try:
                    parent = el.find_element(By.XPATH, "./ancestor-or-self::*[1]")
                    whole = " ".join(
                        e.text.strip()
                        for e in parent.find_elements(By.XPATH, ".//*[normalize-space()]")
                        if e.text
                    ).strip()
                    if whole:
                        txt = whole
                except Exception:
                    pass
                et, short = classify_privatecompany2_page_dump(txt)
                self._log_and_mark_failure(f"Vehicle details error: {short}")
                raise ConversionFailure(et, short) from None
        except ConversionFailure:
            raise
        except Exception:
            pass

    def _check_protection_effective_term_error(self) -> None:
        d = self.driver
        try:
            for s in d.find_elements(By.CSS_SELECTOR, "small.error"):
                if not s.is_displayed():
                    continue
                txt = (s.text or "").strip()
                if not txt:
                    continue
                low = txt.lower()
                if ("effective term under 12 months" in low) and ("miles left on the protection" in low):
                    self._log_and_mark_failure(f"Protection error: {txt}")
                    raise RuntimeError(txt) from None
        except RuntimeError:
            raise
        except Exception:
            pass

    def _click_generic_checkbox_then_next(self) -> None:
        """V4 auto Step-1 Next with address skip when checkbox or warning appears."""
        d = self.driver
        try:
            spans = [s for s in d.find_elements(By.CSS_SELECTOR, "span.checkbox[tabindex='0']") if s.is_displayed()]
            if spans:
                try:
                    robust_click(d, spans[0])
                    _pause(0.4)
                except Exception:
                    pass
        except Exception:
            pass

        clicked = False
        self._ensure_credit_score_authorized()
        try:
            nxt = self.wait_clickable(By.ID, "check-customer-existence", timeout=25)
            robust_click(d, nxt)
            _pause(1.0)
            clicked = True
            self.log("Clicked Next via #check-customer-existence")
        except Exception:
            try:
                nxt = self.wait_clickable(By.ID, "submit-start-application", timeout=10)
                robust_click(d, nxt)
                _pause(1.0)
                clicked = True
                self.log("Clicked Next via #submit-start-application (fallback)")
            except Exception as e:
                self.log(f"Step-1 Next click issue: {e}")

        if clicked:
            _pause(2.0)
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed after clicking Next - browser restart needed")
            self._wait_page_ready(timeout=30)
            try:
                checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
                if checkbox.is_displayed() and not checkbox.is_selected():
                    self.log("Skip Address Validation checkbox appeared after Next → checking it now")
                    if self._check_and_click_skip_address_validation():
                        _pause(0.6)
                        self._retry_next_after_skip()
                        _pause(2.0)
                        if not self._check_chrome_alive():
                            raise RuntimeError(
                                "Chrome crashed after address validation skip - browser restart needed"
                            )
                        self._wait_page_ready(timeout=30)
            except NoSuchElementException:
                pass
            except Exception as e:
                self.log(f"Early address validation check issue (continuing): {e}")
            self.log("Page transition complete, waiting for protection page...")

        self._handle_existing_customer_modal()
        _pause(1.2)
        if not self._check_chrome_alive():
            raise RuntimeError("Chrome crashed during error check - browser restart needed")
        if self._check_vin_already_exists_error():
            raise RuntimeError(
                "VIN already exists in system — Auto row stopped after Step 1 Next "
                "(protections/payment skipped). Put an unused VIN in the CSV and re-run."
            )

        _pause(1.5)
        try:
            checkbox_present = False
            try:
                checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
                if checkbox.is_displayed():
                    checkbox_present = True
                    self.log("Skip Address Validation checkbox detected after Next click")
            except Exception:
                pass
            warning_present = self._address_validation_warning_present()
            if warning_present or checkbox_present:
                self.log("Address validation issue detected → enabling Skip Address Validation.")
                if self._check_and_click_skip_address_validation():
                    _pause(0.6)
                    try:
                        checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
                        if not checkbox.is_selected():
                            self.log("⚠ Checkbox not selected, trying again...")
                            _pause(0.5)
                            self._check_and_click_skip_address_validation()
                    except Exception:
                        pass
                    _pause(0.5)
                    self._retry_next_after_skip()
                    _pause(2.0)
                    if not self._check_chrome_alive():
                        raise RuntimeError("Chrome crashed after retry - browser restart needed")
                    self._wait_page_ready(timeout=30)
                else:
                    self.log("⚠ Failed to check Skip Address Validation, but continuing...")
        except Exception as e:
            self.log(f"Address warning handling error (ignored): {e}")

        if clicked:
            self._check_vehicle_details_error()

    def _page_has_postal_pushback(self) -> bool:
        try:
            for att in self.driver.find_elements(By.CSS_SELECTOR, "div.attention"):
                if att.is_displayed():
                    text = (att.text or "").strip()
                    if text and _is_postal_code_pushback(text):
                        return True
        except Exception:
            pass
        for snippet in self._collect_privatecompany2_diagnostics("step1"):
            if _is_postal_code_pushback(snippet):
                return True
        return False

    def _click_step1_next_lightweight(self) -> None:
        d = self.driver
        for btn_id in ("check-customer-existence", "submit-start-application"):
            try:
                nxt = d.find_element(By.ID, btn_id)
                if nxt.is_displayed() and nxt.is_enabled():
                    robust_click(d, nxt)
                    _pause(1.0)
                    self._handle_existing_customer_modal()
                    return
            except Exception:
                continue

    def _page_has_city_blank_pushback(self) -> bool:
        try:
            scraped = self._collect_privatecompany2_diagnostics("step1")
            if scraped and _privatecompany2_city_blank_message(scraped[0]):
                return True
        except Exception:
            pass
        return False

    _CITY_RETRY_CAP = 3

    def _city_retry_allowed(self) -> bool:
        """8.16.10: cap Step-1 city/region retries per attempt (was ~20+ loops)."""
        count = int(getattr(self, "_city_retry_count", 0) or 0)
        if count >= self._CITY_RETRY_CAP:
            return False
        self._city_retry_count = count + 1
        return True

    def _retry_step1_city_blank(self) -> bool:
        """QoL-N23: re-select city/region when PrivateCompany2 says Customer City can't be blank."""
        if not self._city_retry_allowed():
            return False
        if not self._region_city_candidates:
            self._region_city_candidates = self._all_region_city_options()
            self._region_city_index = -1
        if self._retry_step1_alternate_region():
            return True
        if not self._city_csv_value:
            return False
        if not self._city_field_value():
            self._requery_region_with_city(self._city_csv_value)
        try:
            chosen = self._select_city_and_store_candidates(
                self._city_csv_value, wait_seconds=12.0
            )
            if not chosen:
                return False
            self._city_selected = chosen
            self.log(f"QoL-N23: re-selected city after blank pushback: {chosen}")
            if self.mode == "auto":
                self._click_step1_next_lightweight()
            else:
                self.step1_next()
            return True
        except Exception as e:
            self.log(f"City blank retry issue: {e}")
            return False

    def _ensure_city_after_duplicate_modal(self) -> None:
        if not self._city_csv_value:
            return
        if not self._page_has_city_blank_pushback():
            return
        self.log("QoL-N23: re-selecting city after duplicate customer modal")
        chosen = self._select_city_and_store_candidates(self._city_csv_value, wait_seconds=10.0)
        if chosen:
            self._city_selected = chosen

    def _retry_step1_alternate_region(self) -> bool:
        if self._region_city_index + 1 >= len(self._region_city_candidates):
            return False
        if getattr(self, "_city_retry_count", 0) > self._CITY_RETRY_CAP:
            return False
        self._region_city_index += 1
        option = self._region_city_candidates[self._region_city_index]
        d = self.driver
        try:
            el = d.find_element(By.ID, "region_select")
            if not el.is_displayed():
                return False
            select_region_city_option(el, option, d)
            self._city_selected = option
            self.log(
                f"QoL-N20: retry Step 1 with region option {option} "
                f"({self._region_city_index + 1}/{len(self._region_city_candidates)})"
            )
            self._region_city_retry_note = f"region retry: {option}"
        except Exception as e:
            self.log(f"Region retry select issue: {e}")
            return False
        if self.mode == "auto":
            self._click_step1_next_lightweight()
        else:
            self.step1_next()
        return True

    def _wait_step1_until_protections(
        self, deadline: float, *, home_address_retry: bool = False
    ) -> tuple[bool, str, str]:
        while time.time() < deadline:
            self.check_abort()
            if self.mode == "auto" and self._check_vin_already_exists_error():
                raise RuntimeError(
                    "VIN already exists in system — Auto row stopped after Step 1 Next "
                    "(protections/payment skipped). Put an unused VIN in the CSV and re-run."
                )
            if self._protections_ready():
                self.log("Protections page ready.")
                return True, "", ""
            if self._page_has_postal_pushback() and self._retry_step1_alternate_region():
                _pause(1.0)
                continue
            if self._page_has_city_blank_pushback():
                if self._retry_step1_city_blank():
                    _pause(1.0)
                    continue
                if int(getattr(self, "_city_retry_count", 0) or 0) >= self._CITY_RETRY_CAP:
                    # 8.16.10: fail fast instead of polling 50s+20s with City blank.
                    self.log("City still blank after capped retries — failing row now")
                    et, em = self._classify_step1_blocker()
                    return False, et, em
            if home_address_retry and self._address_verification_issue_present():
                self.log("Still on Start Application with address verification issue — skipping validation.")
                if self._check_and_click_skip_address_validation():
                    self._retry_next_after_skip()
                _pause(1.0)
                continue
            self._handle_existing_customer_modal()
            _pause(1.0)
        self.log("Protections UI did not load within 50s.")
        # step1_next()/_click_generic_checkbox_then_next() is a single click
        # attempt with no verification it actually advanced the page. If it
        # silently didn't register, this 50s poll just watches a page that
        # never left Step 1 — no known blocker (duplicate modal, address,
        # credit auth) would show either, since nothing was ever submitted.
        # That's indistinguishable from a genuine unknown block, so retry the
        # Step-1 Next click once before falling back to step1_unknown.
        self.log("Protections UI missing after 50s — retrying Step-1 Next once before giving up")
        try:
            if home_address_retry:
                self.step1_next()
            else:
                self._click_generic_checkbox_then_next()
        except Exception as e:
            self.log(f"Step-1 Next retry click issue: {e}")
        retry_deadline = time.time() + 20
        while time.time() < retry_deadline:
            self.check_abort()
            if self.mode == "auto" and self._check_vin_already_exists_error():
                raise RuntimeError(
                    "VIN already exists in system — Auto row stopped after Step 1 Next "
                    "(protections/payment skipped). Put an unused VIN in the CSV and re-run."
                )
            if self._protections_ready():
                self.log("Protections page ready after Step-1 Next retry.")
                return True, "", ""
            self._handle_existing_customer_modal()
            _pause(1.0)
        et, em = self._classify_step1_blocker()
        return False, et, em

    def advance_step1_auto(self) -> tuple[bool, str, str]:
        """V4-style auto Step 1 → protections (address skip + vehicle error checks)."""
        self._click_generic_checkbox_then_next()
        return self._wait_step1_until_protections(time.time() + 50, home_address_retry=False)

    def advance_from_step1_to_protections(self) -> tuple[bool, str, str]:
        """Shared Home Step-1 advance: Next → address skip if needed → protections."""
        self.step1_next()
        self._home_proactive_address_after_next()
        return self._wait_step1_until_protections(time.time() + 50, home_address_retry=True)

    def go_to_select_protections(self) -> tuple[bool, str, str]:
        """Home alias — same Step-1 advance as Auto."""
        return self.advance_from_step1_to_protections()

    def _address_verification_issue_present(self) -> bool:
        """Home/Auto Step-1: address found but apartment/suite detail needed."""
        d = self.driver
        needles = (
            "more information is needed",
            "apartment, suite, or box number",
            "Customer Address 1 you entered was found",
        )
        try:
            for att in d.find_elements(By.CSS_SELECTOR, "div.attention"):
                if att.is_displayed():
                    text = (att.text or "").lower()
                    if any(n.lower() in text for n in needles):
                        return True
        except Exception:
            pass
        try:
            for err in d.find_elements(
                By.XPATH,
                "//div[contains(@class,'field_errors') and contains(translate(., "
                "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'more information is needed')]",
            ):
                if err.is_displayed() and (err.text or "").strip():
                    return True
        except Exception:
            pass
        try:
            addr = d.find_element(By.ID, "quote_customer_attributes_address_1")
            classes = (addr.get_attribute("class") or "").lower()
            if "invalid" in classes:
                return True
        except Exception:
            pass
        return False

    def _skip_address_checkbox_visible(self) -> bool:
        try:
            lbl = self.driver.find_element(
                By.XPATH, "//label[@for='quote_customer_attributes_skip_address_validation']"
            )
            return lbl.is_displayed()
        except Exception:
            return False

    def _check_and_click_skip_address_validation(self) -> bool:
        """Must click the custom checkbox span for Skip Address Validation."""
        d = self.driver
        _pause(0.8)
        try:
            checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
            if checkbox.is_selected():
                self.log("Skip Address Validation already checked")
                return True
        except Exception:
            checkbox = None

        # Prefer the visible Foundation checkbox span inside the label (required click target)
        strategies = [
            "//label[@for='quote_customer_attributes_skip_address_validation']//span[@class='checkbox' and @tabindex='0']",
            "//label[contains(., 'Skip Address Validation')]//span[contains(@class,'checkbox')][@tabindex='0']",
            "//label[@for='quote_customer_attributes_skip_address_validation']",
        ]
        for xp in strategies:
            try:
                els = d.find_elements(By.XPATH, xp)
                for el in els:
                    if not el.is_displayed():
                        continue
                    d.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                    robust_click(d, el)
                    _pause(0.4)
                    try:
                        checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
                        if checkbox.is_selected():
                            self.log("✓ Checked: Skip Address Validation (via label/span click)")
                            return True
                    except Exception:
                        pass
            except Exception:
                continue

        # JS force-check as last resort
        try:
            checkbox = d.find_element(By.ID, "quote_customer_attributes_skip_address_validation")
            d.execute_script(
                "arguments[0].checked = true;"
                "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));"
                "arguments[0].dispatchEvent(new Event('click', {bubbles: true}));",
                checkbox,
            )
            # also click the visible span so UI state matches
            try:
                span = d.find_element(
                    By.XPATH,
                    "//label[@for='quote_customer_attributes_skip_address_validation']"
                    "//span[@class='checkbox' and @tabindex='0']",
                )
                robust_click(d, span)
            except Exception:
                pass
            _pause(0.3)
            if checkbox.is_selected():
                self.log("✓ Checked: Skip Address Validation (via JavaScript)")
                return True
        except Exception:
            pass

        self.log("⚠ Could not check Skip Address Validation checkbox after all strategies")
        return False

    def _retry_next_after_skip(self) -> bool:
        d = self.driver
        self._ensure_credit_score_authorized()
        for btn_id, msg in (
            ("check-customer-existence", "Retried Next after checking Skip Address Validation (#check-customer-existence)."),
            ("submit-start-application", "Retried Next after checking Skip Address Validation (#submit-start-application)."),
        ):
            try:
                nxt = self.wait_clickable(By.ID, btn_id, timeout=8)
                robust_click(d, nxt)
                _pause(0.8)
                self.log(msg)
                self._handle_existing_customer_modal()
                return True
            except Exception:
                continue
        return False

    # ------------------------------------------------------------------
    # PROPOSAL: duplicate-customer popup guard (see popup_guard.py)
    # ------------------------------------------------------------------
    def _guard_mode(self) -> str:
        """log_only | enforce | off - env NCB_POPUP_GUARD; when unset uses popup_guard.DEFAULT_MODE (log_only)."""
        return (os.environ.get("NCB_POPUP_GUARD") or POPUP_GUARD_DEFAULT_MODE).strip().lower()

    def _guard_row_identity(self) -> tuple[str, str, str, str]:
        row = self._guard_row or {}
        first = str(row.get("Customer First Name", "") or "").strip()
        last = str(row.get("Customer Last Name", "") or "").strip()
        cell = only_digits(row.get("Cell Phone", ""))
        email = str(row.get("Email", "") or "").strip()
        return first, last, cell, email

    def _read_customer_id_hint(self) -> str:
        """Best-effort PrivateCompany2 customer id from hidden form fields. '' when not exposed.
        NOTE: selectors are UNVERIFIED against live PrivateCompany2 - confirm with one test quote."""
        d = self.driver
        for css in (
            "input[id$='customer_attributes_id']",
            "input[name$='[customer_attributes][id]']",
            "input#quote_customer_id",
            "input[name='quote[customer_id]']",
        ):
            try:
                for el in d.find_elements(By.CSS_SELECTOR, css):
                    v = (el.get_attribute("value") or "").strip()
                    if v:
                        return v
            except Exception:
                continue
        return ""

    def _modal_text_of_button(self, btn) -> str:
        try:
            dlg = btn.find_element(
                By.XPATH, "./ancestor::*[contains(@class,'modal') or contains(@class,'reveal') or @role='dialog'][1]"
            )
            return dlg.text or ""
        except Exception:
            return ""

    def _guarded_click_yes(self, modal, yes_btn, from_watcher: bool = False) -> None:
        """Read the matched customer FIRST; click Yes only when it is this row's customer."""
        with self._guard_lock:
            if self._pending_dup_failure is not None:
                return  # already blocked this attempt; do not spam logs / re-evaluate
            mode = "log_only"
            try:
                mode = self._guard_mode()
                first, last, cell, email = self._guard_row_identity()
                try:
                    text = (modal.text if modal is not None else self._modal_text_of_button(yes_btn)) or ""
                except Exception:
                    text = ""
                cust_before = self._read_customer_id_hint()
                dec = _pg_decide_yes(text, email, cell)
                self.log(
                    f"[popup-guard] mode={mode} row='{first} {last}' row_email='{email}' row_cell='{cell}' "
                    f"popup_matched_email='{dec.matched_email}' privatecompany2_customer_id_before='{cust_before or 'n/a'}' "
                    f"decision={'YES' if dec.allow else 'BLOCK'} ({dec.reason})"
                )
                if mode != "off" and not dec.allow:
                    msg = (
                        f"PrivateCompany2 says this quote's customer matches an existing customer whose email is "
                        f"'{dec.matched_email or 'unreadable'}', which is not this row's email "
                        f"('{email}') or phone fallback ('{cell}@example.net'). Not clicking Yes - that would edit "
                        f"another customer's name/phone/email. Row: {first} {last}. "
                        f"PrivateCompany2 customer id before: {cust_before or 'n/a'}. Popup text: {self._clip_diag(text, 240)}"
                    )
                    if mode == "enforce":
                        try:
                            self._fail_conversion(POPUP_GUARD_ERROR_TYPE, msg)
                        except ConversionFailure as cf:
                            self._pending_dup_failure = cf
                            raise
                    self.log("[popup-guard] log_only: WOULD have blocked this row; clicking Yes as the old code did")
            except ConversionFailure:
                raise
            except Exception as _pg_err:
                if mode == "enforce":
                    raise
                self.log(f"[popup-guard] evaluation error (mode={mode}): {_pg_err}; clicking Yes as the old code did")
            try:
                self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", yes_btn)
            except Exception:
                pass
            robust_click(self.driver, yes_btn)
            _pause(0.5)
            self._dup_modal_accepted = True
            if not from_watcher:  # the old watcher never touched city; keep it that way
                self._ensure_city_after_duplicate_modal()
            self.log(
                f"[popup-guard] clicked Yes; privatecompany2_customer_id_after='{self._read_customer_id_hint() or 'n/a'}'"
            )

    def _guard_check_contact_prefill(self, row, cell_el) -> None:
        """Best effort (UNVERIFIED selectors): right before the bot overwrites phone/email on the contact
        step, log what PrivateCompany2 pre-filled and refuse if it belongs to a different person."""
        mode = self._guard_mode()
        if mode == "off":
            return
        d = self.driver
        try:
            pre_cell = (cell_el.get_attribute("value") or "").strip()
        except Exception:
            pre_cell = ""
        try:
            pre_email = (
                d.find_element(By.ID, "quote_customer_attributes_user_attributes_email").get_attribute("value") or ""
            ).strip()
        except Exception:
            pre_email = ""
        pre_first = pre_last = ""
        try:
            pre_first = (d.find_element(By.ID, "quote_customer_attributes_first_name").get_attribute("value") or "").strip()
            pre_last = (d.find_element(By.ID, "quote_customer_attributes_last_name").get_attribute("value") or "").strip()
        except Exception:
            pass
        first, last, cell, email = self._guard_row_identity()
        conflict = _pg_prefill_conflict(pre_cell, pre_email, cell, email)
        if pre_first and not _pg_names_match(_pg_name_key(pre_first, pre_last), _pg_name_key(first, last)):
            conflict = (conflict + "; " if conflict else "") + f"pre-filled name '{pre_first} {pre_last}' != row name '{first} {last}'"
        cust_id = self._read_customer_id_hint()
        self.log(
            f"[popup-guard] contact step BEFORE overwrite: prefilled_cell='{pre_cell}' prefilled_email='{pre_email}' "
            f"prefilled_name='{pre_first} {pre_last}' privatecompany2_customer_id='{cust_id or 'n/a'}' "
            f"dup_modal_accepted={self._dup_modal_accepted} conflict={conflict or 'none'}"
        )
        if conflict and self._dup_modal_accepted and mode == "enforce":
            self._fail_conversion(
                POPUP_GUARD_ERROR_TYPE,
                f"Existing PrivateCompany2 customer attached after the duplicate popup carries different identity "
                f"({conflict}); refusing to overwrite its phone/email. PrivateCompany2 customer id: {cust_id or 'n/a'}",
            )

    def _handle_existing_customer_modal(self, from_watcher: bool = False) -> None:
        if from_watcher and self._pending_dup_failure is not None:
            return  # already blocked this attempt
        try:
            for m in self.driver.find_elements(By.ID, "modal-found-customer-email"):
                if not m.is_displayed():
                    continue
                yes = m.find_elements(By.ID, "yes-button-modal")
                if not yes:
                    yes = m.find_elements(By.XPATH, ".//button[normalize-space()='Yes']")
                if yes:
                    self.log("Duplicate customer modal detected - evaluating (popup guard) before any click")
                    self._guarded_click_yes(m, yes[0], from_watcher=from_watcher)
                    return
            if from_watcher:
                return  # old watcher only handled #modal-found-customer-email; no page-wide Yes fallback from the 1s thread
            # Fallback global Yes - but a found-customer dialog must NEVER be clicked blindly.
            for b in self.driver.find_elements(By.XPATH, "//button[normalize-space()='Yes']"):
                if not b.is_displayed():
                    continue
                if _pg_is_found_text(self._modal_text_of_button(b)):
                    self._guarded_click_yes(None, b, from_watcher=from_watcher)
                    return
                robust_click(self.driver, b)
                _pause(0.5)
                self._ensure_city_after_duplicate_modal()
                return
        except ConversionFailure as cf:
            self._pending_dup_failure = cf  # worker re-raises via check_abort(); also raise directly when on the worker thread
            if from_watcher:
                return
            raise
        except Exception as e:
            self.log(f"Could not evaluate/click Yes on duplicate customer modal (NOT clicking blindly). {e}")

    def _find_coverage_start_date_controls(self):
        """Locate Coverage Start Date combox + optional text input. Returns (select_el, text_input)."""
        d = self.driver
        select_el = None
        deadline = time.time() + 12
        while time.time() < deadline and select_el is None:
            candidates = []
            for xp in (
                "//label[contains(translate(normalize-space(.),'COVERAGE START DATE','coverage start date'),"
                "'coverage start')]/following::div[contains(@class,'with-combox')][1]//select[contains(@class,'combox')]",
                "//*[contains(translate(normalize-space(.),'COVERAGE START DATE','coverage start date'),"
                "'coverage start date')]/ancestor::div[contains(@class,'field') or contains(@class,'columns')]"
                "[1]//select[contains(@class,'combox')]",
                "//div[contains(@class,'with-combox')]//select[contains(@class,'combox')]",
            ):
                try:
                    candidates.extend(d.find_elements(By.XPATH, xp))
                except Exception:
                    pass
            for sel in candidates:
                try:
                    if not sel.is_displayed():
                        continue
                    opts = Select(sel).options
                    labels = [(o.text or "").strip().lower() for o in opts]
                    values = [(o.get_attribute("value") or "").strip() for o in opts]
                    if any(lbl == "today" for lbl in labels) or any(
                        re.match(r"\d{1,2}/\d{1,2}/\d{4}$", v or "") for v in values
                    ):
                        select_el = sel
                        break
                except Exception:
                    continue
            if select_el is None:
                _pause(0.5)

        text_input = None
        if select_el is not None:
            try:
                wrap = select_el.find_element(By.XPATH, "./ancestor::div[contains(@class,'with-combox')][1]")
                for inp in wrap.find_elements(By.CSS_SELECTOR, "input[type='text']"):
                    if inp.is_displayed():
                        text_input = inp
                        break
            except Exception:
                pass
        return select_el, text_input

    def _read_coverage_start_date_value(self, select_el, text_input) -> str:
        """Read Coverage Start Date from visible text input and/or selected dropdown option."""
        if text_input is not None:
            try:
                v = (text_input.get_attribute("value") or "").strip()
                if v:
                    return v
            except Exception:
                pass
        if select_el is not None:
            try:
                opt = Select(select_el).first_selected_option
                t = (opt.text or "").strip()
                if t:
                    return t
                v = (opt.get_attribute("value") or "").strip()
                if v:
                    return v
            except Exception:
                pass
        return ""

    def _dates_match_effective(self, wanted_mmddyyyy, seen) -> bool:
        want = normalize_effective_date_mmddyyyy(wanted_mmddyyyy)
        if not want:
            return False
        got = normalize_effective_date_mmddyyyy(seen)
        return bool(got and want == got)

    def _readback_is_today(self, seen) -> bool:
        s = str(seen or "").strip().lower()
        if s == "today":
            return True
        today = datetime.now().strftime("%m/%d/%Y")
        return self._dates_match_effective(today, seen)

    def _select_coverage_start_date_today(self, select_el, text_input, d) -> bool:
        """Select Today on Coverage Start Date; return True when readback looks like Today."""
        for attempt in range(2):
            try:
                if attempt:
                    select_el, text_input = self._find_coverage_start_date_controls()
                    if select_el is None:
                        break
                sel = Select(select_el)
                for o in sel.options:
                    if (o.text or "").strip().lower() == "today":
                        sel.select_by_visible_text(o.text.strip())
                        _dispatch_change_and_blur(d, select_el)
                        _pause(0.4)
                        seen = self._read_coverage_start_date_value(select_el, text_input)
                        if self._readback_is_today(seen):
                            self.log("Coverage Start Date set to Today")
                            return True
                for o in sel.options:
                    v = (o.get_attribute("value") or "").strip()
                    if v and self._readback_is_today(v):
                        sel.select_by_value(v)
                        _dispatch_change_and_blur(d, select_el)
                        _pause(0.4)
                        seen = self._read_coverage_start_date_value(select_el, text_input)
                        if self._readback_is_today(seen):
                            self.log(f"Coverage Start Date set to Today (option {o.text or v})")
                            return True
            except StaleElementReferenceException:
                if attempt == 0:
                    _pause(0.8)
                    continue
                self.log("Coverage Start Date 'Today' select issue: stale element after term change")
            except Exception as e:
                self.log(f"Coverage Start Date 'Today' select issue: {e}")
            break
        return False

    def _try_set_coverage_start_date_from_csv(
        self, select_el, text_input, d, effective: str
    ) -> bool:
        """Try CSV Effective Date; return True only when readback matches wanted date."""
        if text_input is not None:
            try:
                set_input_exact(text_input, effective, d)
                _dispatch_change_and_blur(d, select_el)
                _pause(0.4)
                seen = self._read_coverage_start_date_value(select_el, text_input)
                if self._dates_match_effective(effective, seen):
                    self.log(f"Coverage Start Date set from Effective Date: {effective}")
                    return True
            except Exception as e:
                self.log(f"Coverage Start Date text input issue: {e}")

        try:
            Select(select_el).select_by_value(effective)
            _dispatch_change_and_blur(d, select_el)
            _pause(0.4)
            seen = self._read_coverage_start_date_value(select_el, text_input)
            if self._dates_match_effective(effective, seen):
                self.log(f"Coverage Start Date selected by value: {effective}")
                return True
        except Exception:
            pass

        try:
            Select(select_el).select_by_visible_text(effective)
            _dispatch_change_and_blur(d, select_el)
            _pause(0.4)
            seen = self._read_coverage_start_date_value(select_el, text_input)
            if self._dates_match_effective(effective, seen):
                self.log(f"Coverage Start Date selected by text: {effective}")
                return True
        except Exception as e:
            self.log(f"Coverage Start Date select by text issue: {e}")

        return False

    def _set_coverage_start_date_home(self, row, *, force_today: bool = False) -> None:
        """Set Coverage Start Date: Today first; CSV Effective Date only if Today does not stick.

        force_today is accepted for compatibility but uses the same Today-first path.
        """
        del force_today  # same logic on Yes-retry
        d = self.driver
        select_el, text_input = self._find_coverage_start_date_controls()
        if select_el is None:
            self.log("Coverage Start Date control not found (may be absent for this plan) — continuing.")
            return

        if self._select_coverage_start_date_today(select_el, text_input, d):
            return

        raw = row_get_ci(row, "Effective Date", "Coverage Start Date", "effective date")
        effective = normalize_effective_date_mmddyyyy(raw)
        if effective and self._try_set_coverage_start_date_from_csv(select_el, text_input, d, effective):
            self.log(
                f"Coverage Start Date set from Effective Date (Today did not stick): {effective}"
            )
            return

        seen = self._read_coverage_start_date_value(select_el, text_input)
        if effective:
            self.log(
                "Coverage Start Date: Today and CSV Effective Date did not stick "
                f"(wanted {effective!r}, saw {seen!r}) — continuing"
            )
        else:
            self.log("Coverage Start Date: Today did not stick and Effective Date blank — continuing")

    _AUTO_COMBOX_EXCLUDE_CLASSES = (
        "label-select",
        "special-terms",
        "coverage-names-select",
        "coverage-deductible-select",
    )

    def _find_combox_by_option_value(self, option_value: str):
        """Find a visible select.combox whose options include option_value."""
        d = self.driver
        want = str(option_value or "").strip()
        if not want:
            return None
        for sel in d.find_elements(By.CSS_SELECTOR, "select.combox"):
            try:
                if not sel.is_displayed():
                    continue
            except Exception:
                continue
            classes = (sel.get_attribute("class") or "").split()
            if any(c in self._AUTO_COMBOX_EXCLUDE_CLASSES for c in classes):
                continue
            try:
                for o in Select(sel).options:
                    if (o.get_attribute("value") or "").strip() == want:
                        return sel
            except Exception:
                continue
        return None

    def _find_protection_mileage_limit_input(self, mileage_policy_sel=None):
        """Locate protections-page mileage input near mileage policy / Mileage label."""
        d = self.driver
        for xp in (
            "//label[contains(translate(normalize-space(.),'MILEAGE','mileage'),'mileage') "
            "and not(contains(translate(normalize-space(.),'POLICY','policy'),'policy'))]"
            "/following::input[@type='text'][1]",
            "//*[contains(translate(normalize-space(.),'MILEAGE','mileage'),'mileage') "
            "and not(contains(translate(normalize-space(.),'POLICY','policy'),'policy'))]"
            "/following::input[@type='text'][1]",
        ):
            try:
                for inp in d.find_elements(By.XPATH, xp):
                    try:
                        if inp.is_displayed():
                            return inp
                    except Exception:
                        continue
            except Exception:
                continue

        scopes = []
        if mileage_policy_sel is not None:
            for xp in (
                "./ancestor::div[contains(@class,'field') or contains(@class,'columns')][1]",
                "./ancestor::div[contains(@class,'row')][1]",
                "./parent::*",
            ):
                try:
                    scopes.append(mileage_policy_sel.find_element(By.XPATH, xp))
                except Exception:
                    pass
        scopes.append(d)

        for scope in scopes:
            try:
                for inp in scope.find_elements(By.CSS_SELECTOR, "input[type='text'][maxlength='11']"):
                    try:
                        if inp.is_displayed():
                            return inp
                    except Exception:
                        continue
            except Exception:
                continue

        for scope in scopes:
            try:
                for inp in scope.find_elements(By.CSS_SELECTOR, "input[type='text']"):
                    try:
                        if not inp.is_displayed():
                            continue
                        ml = (inp.get_attribute("maxlength") or "").strip()
                        if ml == "11":
                            return inp
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    def _set_mileage_policy_current_miles(self) -> bool:
        """Select 'From Current Miles' on Auto protections mileage policy dropdown."""
        d = self.driver
        sel = self._find_combox_by_option_value("current_mileage_policy")
        if sel is None:
            self.log("Mileage policy dropdown not found (may be absent for this plan) — continuing.")
            return False
        try:
            s = Select(sel)
            picked = None
            try:
                s.select_by_value("current_mileage_policy")
                picked = "From Current Miles"
            except Exception:
                picked = pick_from_dropdown_by_text_like(
                    sel,
                    "From Current Miles",
                    fallbacks=("From current miles",),
                )
            _dispatch_change_and_blur(d, sel)
            _pause(0.5)
            readback = (Select(sel).first_selected_option.get_attribute("value") or "").strip()
            label = (Select(sel).first_selected_option.text or "").strip()
            if readback == "current_mileage_policy" or "current" in (picked or label).lower():
                self.log(f"Mileage policy selected: {label or picked or 'From Current Miles'}")
                return True
            self.log(f"Mileage policy readback unexpected: {readback!r} / {label!r}")
        except Exception as e:
            self.log(f"Mileage policy select issue: {e}")
        return False

    def _set_protection_mileage_limit_from_csv(self, row, mileage_policy_sel=None) -> bool:
        """Copy CSV Mileage into protections-page mileage limit field."""
        raw = only_digits(row_get_ci(row, "Mileage", "mileage"))
        if not raw:
            self.log("CSV Mileage blank — skip protections mileage limit field.")
            return False
        d = self.driver
        inp = self._find_protection_mileage_limit_input(mileage_policy_sel)
        if inp is None:
            self.log("Protections mileage limit input not found — continuing.")
            return False
        try:
            d.execute_script("arguments[0].scrollIntoView({block:'center'});", inp)
            _pause(0.2)
            set_input_exact(inp, raw, d)
            _dispatch_change_and_blur(d, inp)
            _pause(0.4)
            readback = only_digits(inp.get_attribute("value") or "")
            if readback == raw:
                self.log(f"Protections mileage limit set from CSV Mileage: {raw}")
                return True
            self.log(f"Protections mileage limit readback mismatch (wanted {raw!r}, got {readback!r})")
        except Exception as e:
            self.log(f"Protections mileage limit input issue: {e}")
        return False

    def _set_auto_protection_supplemental_fields(self, row) -> None:
        """Auto protections: Coverage Start Date Today, mileage policy, mileage limit."""
        _pause(1.2)
        mileage_policy_sel = self._find_combox_by_option_value("current_mileage_policy")
        self._set_coverage_start_date_home(row)
        self._mark_protection_step("Coverage Start Date")
        _pause(0.6)
        if mileage_policy_sel is None:
            mileage_policy_sel = self._find_combox_by_option_value("current_mileage_policy")
        if self._set_mileage_policy_current_miles():
            self._mark_protection_step("Mileage Policy")
            _pause(0.5)
        self._set_protection_mileage_limit_from_csv(row, mileage_policy_sel)
        self._mark_protection_step("Mileage Limit")
        _pause(0.6)


    # --- protections ------------------------------------------------------

    def _label_text_norm(self, lbl) -> str:
        d = self.driver
        try:
            t = (lbl.text or "").strip()
        except Exception:
            t = ""
        if not t:
            try:
                t = (d.execute_script("return (arguments[0].textContent || '').trim();", lbl) or "").strip()
            except Exception:
                t = ""
        return re.sub(r"\s+", " ", t).strip().lower()

    def _is_protection_yes_label(self, lbl) -> bool:
        """True only for protections 'Is this correct?' → Yes (never No / Exclude Tax)."""
        text = self._label_text_norm(lbl)
        # Exact Yes only — PrivateCompany2 also has a No radio with the same value="1"
        if text != "yes":
            return False
        try:
            if not lbl.is_displayed():
                return False
        except Exception:
            return False
        # Prefer labels inside the confirmation prompt when present
        try:
            in_prompt = self.driver.execute_script(
                "return !!(arguments[0].closest && arguments[0].closest('.protection-confirmation-prompt'));",
                lbl,
            )
            if in_prompt:
                return True
        except Exception:
            pass
        return True

    def _find_protection_yes_labels(self):
        d = self.driver
        found = []
        xpaths = (
            "//span[contains(@class,'protection-confirmation-prompt')]"
            "//label[contains(@class,'checkbox-label')]",
            "//*[contains(@class,'protection-confirmation-prompt')]"
            "//label[contains(@class,'checkbox-label')]",
            "//*[contains(translate(normalize-space(.),"
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'is this correct')]"
            "/following::label[contains(@class,'checkbox-label')][position()<=4]",
            "//*[contains(translate(normalize-space(.),"
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'is this correct')]"
            "/ancestor::div[contains(@class,'row') or contains(@class,'columns') or contains(@class,'content')][1]"
            "//label[contains(@class,'checkbox-label')]",
            "//input[@type='radio'][@value='1'][contains(@class,'green-checkbox')]"
            "/following-sibling::label[contains(@class,'checkbox-label')]",
            "//input[@type='radio'][@value='1']/following-sibling::label[contains(@class,'checkbox-label')]",
            "//form[@id='select-protections']//label[contains(@class,'checkbox-label')]",
            "//div[@id='protection_app']//label[contains(@class,'checkbox-label')]",
        )
        for xp in xpaths:
            try:
                for lbl in d.find_elements(By.XPATH, xp):
                    if self._is_protection_yes_label(lbl) and lbl not in found:
                        found.append(lbl)
            except Exception:
                continue
        try:
            for lbl in d.find_elements(By.CSS_SELECTOR, "label.checkbox-label"):
                if self._is_protection_yes_label(lbl) and lbl not in found:
                    found.append(lbl)
        except Exception:
            pass
        return found

    def _protection_yes_is_checked(self, lbl=None) -> bool:
        d = self.driver
        try:
            return bool(
                d.execute_script(
                    """
                    function radioForYesLabel(lbl) {
                      if (!lbl) return null;
                      // DOM: <span><input radio><label>Yes</label></span>
                      // Never use form-wide value="1" — No also has value="1".
                      var r = lbl.previousElementSibling;
                      if (r && r.tagName === 'INPUT' && (r.type || '').toLowerCase() === 'radio') return r;
                      var p = lbl.parentElement;
                      if (p) {
                        for (var c = p.firstElementChild; c; c = c.nextElementSibling) {
                          if (c.tagName === 'INPUT' && (c.type || '').toLowerCase() === 'radio') return c;
                        }
                      }
                      return null;
                    }
                    var labels = arguments[0] ? [arguments[0]] : Array.from(
                      document.querySelectorAll(
                        '.protection-confirmation-prompt label.checkbox-label, #protection_app label.checkbox-label, #select-protections label.checkbox-label'
                      )
                    );
                    for (var i = 0; i < labels.length; i++) {
                      var t = (labels[i].textContent || '').replace(/\\s+/g,' ').trim().toLowerCase();
                      if (t !== 'yes') continue;
                      var r = radioForYesLabel(labels[i]);
                      if (r && r.checked) return true;
                    }
                    return false;
                    """,
                    lbl,
                )
            )
        except Exception:
            return False

    def _click_protection_yes_label(self, lbl) -> bool:
        """Click Yes label checkbox; never select No (both radios use value=1)."""
        d = self.driver
        d.execute_script("arguments[0].scrollIntoView({block:'center'});", lbl)
        _pause(0.2)
        box = None
        try:
            box = lbl.find_element(By.CSS_SELECTOR, "span.checkbox")
        except Exception:
            box = None
        target = box if box is not None else lbl

        try:
            ActionChains(d).move_to_element(target).pause(0.05).click(target).perform()
        except Exception:
            try:
                robust_click(d, target)
            except Exception:
                pass

        ok = d.execute_script(
            """
            var lbl = arguments[0];
            var box = lbl.querySelector('span.checkbox') || lbl;
            try { box.click(); } catch (e) {}
            try { lbl.click(); } catch (e) {}
            function mark(r) {
              if (!r) return false;
              r.checked = true;
              r.setAttribute('checked', 'checked');
              try {
                r.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
              } catch (e) {}
              r.dispatchEvent(new Event('input', {bubbles:true}));
              r.dispatchEvent(new Event('change', {bubbles:true}));
              return !!r.checked;
            }
            // Only the radio that belongs to THIS Yes label (sibling/parent).
            // Do NOT query .protection-confirmation-prompt for value=1 — No shares it.
            var radio = lbl.previousElementSibling;
            if (radio && radio.tagName === 'INPUT' && (radio.type || '').toLowerCase() === 'radio') {
              return mark(radio);
            }
            var parent = lbl.parentElement;
            if (parent) {
              for (var c = parent.firstElementChild; c; c = c.nextElementSibling) {
                if (c.tagName === 'INPUT' && (c.type || '').toLowerCase() === 'radio') {
                  return mark(c);
                }
              }
            }
            return false;
            """,
            lbl,
        )
        _pause(0.5)
        return bool(ok) or self._protection_yes_is_checked(lbl)

    def _confirm_is_this_correct_yes(self) -> bool:
        """Click protections 'Is this correct?' → Yes radio/checkbox and verify it stuck."""
        if self._protection_yes_is_checked():
            self.log("'Is this correct?' Yes already checked")
            return True

        labels = self._find_protection_yes_labels()
        for lbl in labels:
            try:
                if self._click_protection_yes_label(lbl):
                    self.log("Clicked 'Is this correct?' → Yes (verified)")
                    return True
                if self._click_protection_yes_label(lbl) and self._protection_yes_is_checked(lbl):
                    self.log("Clicked 'Is this correct?' → Yes (verified on retry)")
                    return True
            except StaleElementReferenceException:
                continue
            except Exception as e:
                self.log(f"Yes label click attempt issue: {e}")
                continue

        if labels:
            try:
                forced = self.driver.execute_script(
                    """
                    var nodes = document.querySelectorAll(
                      '.protection-confirmation-prompt label.checkbox-label, #protection_app label.checkbox-label'
                    );
                    for (var i = 0; i < nodes.length; i++) {
                      var t = (nodes[i].textContent || '').replace(/\\s+/g,' ').trim().toLowerCase();
                      if (t !== 'yes') continue;
                      var r = nodes[i].previousElementSibling;
                      if (!r || r.tagName !== 'INPUT' || (r.type || '').toLowerCase() !== 'radio') {
                        r = null;
                        var p = nodes[i].parentElement;
                        if (p) {
                          for (var c = p.firstElementChild; c; c = c.nextElementSibling) {
                            if (c.tagName === 'INPUT' && (c.type || '').toLowerCase() === 'radio') {
                              r = c; break;
                            }
                          }
                        }
                      }
                      if (!r) continue;
                      try { (nodes[i].querySelector('span.checkbox') || nodes[i]).click(); } catch (e) {}
                      r.checked = true;
                      r.dispatchEvent(new MouseEvent('click', {bubbles:true}));
                      r.dispatchEvent(new Event('change', {bubbles:true}));
                      if (r.checked) return true;
                    }
                    return false;
                    """
                )
                if forced and self._protection_yes_is_checked():
                    self.log("Clicked 'Is this correct?' → Yes (JS force verified)")
                    return True
            except Exception as e:
                self.log(f"Yes JS force issue: {e}")

        return False

    def _wait_and_confirm_is_this_correct_yes(self, timeout: float = 15) -> bool:
        """Wait for Yes (often only after Coverage Start Date), then click + verify."""
        end = time.time() + timeout
        while time.time() < end:
            if self._confirm_is_this_correct_yes():
                return True
            _pause(0.6)
        self.log("⚠ Timed out waiting for 'Is this correct?' Yes checkbox")
        return False

    def _ensure_protection_confirmed(self) -> None:
        """If PrivateCompany2 says protection was not confirmed, click Yes again."""
        d = self.driver
        for _ in range(3):
            try:
                errs = d.find_elements(
                    By.XPATH,
                    "//small[contains(@class,'error') and contains(normalize-space(.),'Protection was not confirmed')]",
                )
                visible_err = any(e.is_displayed() and (e.text or "").strip() for e in errs)
            except Exception:
                visible_err = False
            if not visible_err:
                return
            self.log("Protection not confirmed → clicking Yes again…")
            self._wait_and_confirm_is_this_correct_yes(timeout=8)
            _pause(0.8)

    def _csv_cost_amount(self, row) -> str:
        return normalize_cost_for_typing(row_get_ci(row, "Cost"))

    def _cost_matches_csv(self, intended: str, current: str) -> bool:
        want = parse_money(intended)
        saw = parse_money(current)
        if want is None or want <= 0:
            return False
        if saw is None or saw <= 0:
            return False
        return abs(want - saw) < 0.02

    def _read_cost_field(self) -> str:
        el = self._find_cost_input()
        if el is None:
            return ""
        try:
            return (el.get_attribute("value") or "").strip()
        except Exception:
            return ""

    def _cost_value_ok(self, intended: str | None = None) -> bool:
        current = self._read_cost_field()
        if intended:
            return self._cost_matches_csv(intended, current)
        saw = parse_money(current)
        return saw is not None and saw > 0

    def _find_cost_input(self):
        """Locate the retail Cost box inside the $ price wrapper — not any 0.00 input."""
        d = self.driver
        self._last_cost_selector = ""

        try:
            for lab in d.find_elements(
                By.XPATH, "//div[contains(@class,'price')]//label[normalize-space()='$']"
            ):
                wrap = lab.find_element(By.XPATH, "./ancestor::div[contains(@class,'price')][1]")
                for inp in wrap.find_elements(By.CSS_SELECTOR, "input[type='text']"):
                    try:
                        if inp.is_displayed():
                            self._last_cost_selector = "div.price label=$ input"
                            return inp
                    except Exception:
                        continue
        except Exception:
            pass

        scoped = (
            ("div.large-2.columns.price input[type='text']", "div.large-2.columns.price input"),
            ("div.columns.price input[placeholder='0.00']", "div.columns.price input[placeholder=0.00]"),
            ("div.columns.price input[type='text']", "div.columns.price input[type=text]"),
        )
        for css, label in scoped:
            try:
                for c in d.find_elements(By.CSS_SELECTOR, css):
                    try:
                        if c.is_displayed():
                            self._last_cost_selector = label
                            return c
                    except Exception:
                        continue
            except Exception:
                continue
        return None

    def _wait_cost_field_stable(self, timeout: float = 8.0, stable_for: float = 2.0) -> str:
        """Wait until the Cost box exists and its value stops changing (PrivateCompany2 reprice)."""
        deadline = time.time() + timeout
        last = None
        stable_since = None
        while time.time() < deadline:
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed while waiting for Cost field - browser restart needed")
            if self._find_cost_input() is None:
                last = None
                stable_since = None
                time.sleep(0.2)
                continue
            current = self._read_cost_field()
            if current == last:
                if stable_since is None:
                    stable_since = time.time()
                elif time.time() - stable_since >= stable_for:
                    return current
            else:
                last = current
                stable_since = time.time()
            time.sleep(0.2)
        return last if last is not None else self._read_cost_field()

    def _apply_cost_value(self, amt: str) -> str:
        """Set Cost once via JS value + input/change/blur (no char-by-char typing)."""
        d = self.driver
        price_input = self._find_cost_input()
        if price_input is None:
            raise RuntimeError("Could not locate Cost input field.")
        d.execute_script("arguments[0].scrollIntoView({block:'center'});", price_input)
        d.execute_script(
            """
            var el = arguments[0], val = arguments[1];
            try { el.focus(); } catch (e) {}
            var proto = window.HTMLInputElement.prototype;
            var desc = Object.getOwnPropertyDescriptor(proto, 'value');
            if (desc && desc.set) { desc.set.call(el, val); } else { el.value = val; }
            el.dispatchEvent(new Event('input', {bubbles:true}));
            el.dispatchEvent(new Event('change', {bubbles:true}));
            try { el.blur(); } catch (e) {}
            el.dispatchEvent(new Event('blur', {bubbles:true}));
            """,
            price_input,
            amt,
        )
        _pause_at_least(1.2, 0.8)
        return self._read_cost_field()

    def _type_cost_value(self, amt: str) -> str:
        """Keyboard fallback — PrivateCompany2 sometimes ignores JS-set values but accepts typing."""
        d = self.driver
        price_input = self._find_cost_input()
        if price_input is None:
            raise RuntimeError("Could not locate Cost input field.")
        d.execute_script("arguments[0].scrollIntoView({block:'center'});", price_input)
        try:
            price_input.click()
        except Exception:
            pass
        try:
            price_input.send_keys(Keys.CONTROL, "a")
            price_input.send_keys(Keys.DELETE)
        except Exception:
            pass
        type_text(price_input, amt, clear=False)
        try:
            price_input.send_keys(Keys.TAB)
        except Exception:
            pass
        _dispatch_change_and_blur(d, price_input)
        _pause_at_least(1.2, 0.8)
        return self._read_cost_field()

    def _log_cost(self, msg: str, wanted: str, saw: str) -> None:
        sel = self._last_cost_selector or "(unknown)"
        extra = ""
        if self._cost_catalog:
            extra += f" catalog='{self._cost_catalog}'"
        if self._cost_finance_limit is not None:
            extra += f" finance_limit={str(self._cost_finance_limit).lower()}"
        self.log(f"{msg}: wanted={wanted} saw='{saw}' selector={sel}{extra}")

    def _enter_cost_from_csv(self, row) -> None:
        if not self._check_chrome_alive():
            raise RuntimeError("Chrome crashed before cost input - browser restart needed")

        amt = self._csv_cost_amount(row)
        if not amt:
            raise RuntimeError("Cost is blank in CSV — cannot fill price field.")

        price_input = None
        for wait_time in (0.5, 1.0, 2.0, 3.0):
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed during cost input search - browser restart needed")
            price_input = self._find_cost_input()
            if price_input is not None:
                break
            _pause(wait_time)

        if price_input is None:
            raise RuntimeError("Could not locate Cost input field after multiple attempts.")

        self._cost_catalog = ""
        self._cost_finance_limit = None

        before = self._wait_cost_field_stable()
        if self._cost_matches_csv(amt, before):
            self._log_cost("Cost already matches CSV", amt, before)
            return
        self._cost_catalog = before

        self._log_cost("Setting Cost via JS", amt, before)
        saw = self._apply_cost_value(amt)
        if self._cost_matches_csv(amt, saw):
            self._log_cost("Entered Cost from CSV", amt, saw)
            return

        self._log_cost("Cost did not stick — waiting for PrivateCompany2 reprice", amt, saw)
        after_wait = self._wait_cost_field_stable()
        if self._cost_matches_csv(amt, after_wait):
            self._log_cost("Cost matched after wait", amt, after_wait)
            return
        self._log_cost("Re-setting Cost once after reprice", amt, after_wait)
        saw = self._apply_cost_value(amt)
        if self._cost_matches_csv(amt, saw):
            self._log_cost("Entered Cost from CSV", amt, saw)
            return

        # PrivateCompany2 is holding the catalog price — take the exception path even when
        # .finance-limit.invalid never rendered, then fall back to real typing.
        self._cost_finance_limit = self._handle_finance_limit_exception()
        if self._cost_finance_limit:
            self._settle_cost_after_finance_limit(row)
            saw = self._read_cost_field()
            if self._cost_matches_csv(amt, saw):
                return

        self._log_cost("Cost still on catalog price — typing it by keyboard", amt, saw)
        saw = self._type_cost_value(amt)
        if self._cost_matches_csv(amt, saw):
            self._log_cost("Entered Cost from CSV by keyboard", amt, saw)
            return

        raise RuntimeError(
            f"Could not set Cost to {amt}: wanted={amt}, saw='{saw}', "
            f"selector={self._last_cost_selector or '(unknown)'}, "
            f"catalog='{self._cost_catalog}', "
            f"finance_limit={str(self._cost_finance_limit).lower()}"
        )

    def _ensure_cost_matches_csv(self, row, *, fail: bool = True) -> None:
        """Re-set Cost if the price box is 0 or does not match CSV."""
        amt = self._csv_cost_amount(row)
        if not amt:
            if fail:
                raise RuntimeError("Cost is blank in CSV — cannot fill price field.")
            return
        saw = self._read_cost_field()
        if self._cost_matches_csv(amt, saw):
            return
        self._log_cost("Cost field does not match CSV — re-entering", amt, saw)
        self._enter_cost_from_csv(row)
        saw = self._read_cost_field()
        if fail and not self._cost_matches_csv(amt, saw):
            raise RuntimeError(
                f"Cost did not stick (wanted {amt}, saw '{saw}', "
                f"selector={self._last_cost_selector or '(unknown)'})"
            )

    def _settle_cost_after_finance_limit(self, row) -> None:
        """After exception Submit, wait for PrivateCompany2 to finish then set Cost once if wiped."""
        _pause_at_least(1.5, 1.5)
        self._wait_cost_field_stable(timeout=6.0)
        amt = self._csv_cost_amount(row)
        if not amt:
            return
        saw = self._read_cost_field()
        if self._cost_matches_csv(amt, saw):
            self._log_cost("Cost still matches CSV after finance-limit", amt, saw)
            return
        self._log_cost("Cost wiped after finance-limit — setting once", amt, saw)
        saw = self._apply_cost_value(amt)
        if self._cost_matches_csv(amt, saw):
            self._log_cost("Cost restored after finance-limit", amt, saw)
        else:
            self._log_cost("Cost still mismatched after finance-limit set", amt, saw)

    def _handle_finance_limit_exception(self) -> bool:
        """Provide Exception Reason when finance-limit blocks cost. True if Submit succeeded."""
        d = self.driver

        def _click_provide_exception():
            try:
                btn = d.find_element(By.XPATH, "//button[normalize-space()='Provide Exception Reason']")
                if btn.is_displayed() and btn.is_enabled():
                    robust_click(d, btn)
                    return True
            except Exception:
                pass
            try:
                containers = [c for c in d.find_elements(By.CSS_SELECTOR, ".finance-limit.invalid") if c.is_displayed()]
                if containers:
                    btns = containers[0].find_elements(
                        By.XPATH, ".//button[contains(normalize-space(),'Provide Exception Reason')]"
                    )
                    for b in btns:
                        if b.is_displayed() and b.is_enabled():
                            robust_click(d, b)
                            return True
            except Exception:
                pass
            return False

        def _type_and_submit_reason():
            box = None
            try:
                containers = [c for c in d.find_elements(By.CSS_SELECTOR, ".finance-limit.invalid") if c.is_displayed()]
                if containers:
                    box = containers[0].find_element(
                        By.XPATH, ".//div[contains(@class,'exception-reason')]//input[@type='text']"
                    )
            except Exception:
                box = None
            if not box:
                try:
                    box = d.find_element(By.XPATH, "//div[contains(@class,'exception-reason')]//input[@type='text']")
                except Exception:
                    box = None
            if not box:
                self.log("Exception reason input not found after clicking Provide Exception Reason.")
                return False
            set_input_exact(box, "privatecompany correct price has been inputted", d)
            _pause(0.3)
            try:
                parent = box.find_element(By.XPATH, "./ancestor::div[contains(@class,'exception-reason')]")
                sub = parent.find_element(By.XPATH, ".//button[contains(normalize-space(),'Submit')]")
                robust_click(d, sub)
                self.log("Submitted exception reason.")
                _pause(1.0)
                return True
            except Exception:
                try:
                    sub = d.find_element(
                        By.XPATH,
                        "//div[contains(@class,'exception-reason')]//button[contains(normalize-space(),'Submit')]",
                    )
                    robust_click(d, sub)
                    self.log("Submitted exception reason (global fallback).")
                    _pause(1.0)
                    return True
                except Exception as e:
                    self.log(f"Exception reason Submit issue: {e}")
            return False

        try:
            clicked = _click_provide_exception()
            if not clicked:
                _pause(0.8)
                clicked = _click_provide_exception()
            if clicked:
                return bool(_type_and_submit_reason())
        except Exception as e:
            self.log(f"Finance-limit handling issue: {e}")
        return False

    def _click_auto_protections_next(self) -> None:
        """Click Protections Next on Auto — validate button, then #protection_options_next fallback."""
        d = self.driver
        selectors = (
            "button.right.validate.select-protections-input[name='commit']",
            "input.submit-section#protection_options_next",
            "#protection_options_next",
        )
        last_err: Exception | None = None
        for css in selectors:
            try:
                btn = self.wait_clickable(By.CSS_SELECTOR, css, timeout=10)
                d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
                _pause(0.2)
                robust_click(d, btn)
                self.log(f"Protections Next clicked ({css})")
                return
            except Exception as e:
                last_err = e
        for css in selectors:
            try:
                for btn in d.find_elements(By.CSS_SELECTOR, css):
                    try:
                        if not btn.is_displayed():
                            continue
                    except Exception:
                        continue
                    d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
                    _pause(0.2)
                    d.execute_script("arguments[0].click();", btn)
                    self.log(f"Protections Next clicked via JS ({css})")
                    return
            except Exception as e:
                last_err = e
        raise RuntimeError(f"Protections Next not clickable: {last_err}")

    def choose_protection_term_cost_auto(self, row) -> str:
        d = self.driver
        policy_note = ""
        if not self._check_chrome_alive():
            raise RuntimeError("Chrome crashed before protection selection - browser restart needed")
        self.log("Waiting for protection selection page to load...")
        self._wait_page_ready(timeout=40)
        _pause(2.0)

        try:
            prot_sel = self.wait_present(By.CSS_SELECTOR, "select.combox.label-select", timeout=45)
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed while waiting for protection select - browser restart needed")
            wanted = str(row_get_ci(row, *PROTECTION_HEADERS) or "").strip()
            options = [
                (o.text or "").strip()
                for o in Select(prot_sel).options
                if (o.text or "").strip()
            ]
            match = pick_matching_protection_label(wanted, options)
            if not match:
                msg = format_plan_unavailable_message(wanted, None, options)
                self.log(f"FS-B33 {msg}")
                raise ConversionFailure(PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE, msg)
            picked = pick_from_dropdown_by_text_like(prot_sel, match, fallbacks=None)
            if not protection_selection_matches_csv(wanted, picked):
                msg = format_plan_unavailable_message(wanted, picked, options)
                self.log(f"FS-B33 {msg}")
                raise ConversionFailure(PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE, msg)
            self.log(f"Protection selected: {picked}")
            self._mark_protection_step("Protection")
            _pause(0.5)
        except Exception as e:
            if isinstance(e, ConversionFailure):
                raise
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed during protection selection - browser restart needed")
            self.log(f"Protection select issue: {e}")
            raise

        try:
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed before term selection - browser restart needed")
            term_el = self.wait_present(By.CSS_SELECTOR, "select.combox.special-terms", timeout=25)
            months_key = auto_term_months_for_protections(row.get("Term", "36"))
            term_result = apply_auto_special_term_select(
                term_el,
                row,
                protection_headers=PROTECTION_HEADERS,
                row_get_ci=row_get_ci,
                auto_term_months_for_protections=auto_term_months_for_protections,
                dispatch_change_and_blur=_dispatch_change_and_blur,
                driver=d,
            )
            if not term_result.picked:
                msg = format_term_select_failure(term_result, months_key)
                self.log(msg)
                raise ConversionFailure("term_select_failed", msg)
            if len(term_result.option_texts) == 1:
                self.log(f"Term: single option {term_result.picked!r}")
            else:
                self.log(f"Term selected: {term_result.picked!r} (CSV {months_key} mo)")
            if term_result.warning:
                policy_note = (
                    f"{policy_note}; {term_result.warning}" if policy_note else term_result.warning
                )
            _pause_at_least(1.5, 1.0)
            self._mark_protection_step("Term")
        except Exception as e:
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed during term selection - browser restart needed")
            self.log(f"Term select issue: {e}")
            raise

        self._set_auto_protection_supplemental_fields(row)

        self.log("Auto: waiting for 'Is this correct?' Yes (after Coverage Start Date / mileage)…")
        if not self._wait_and_confirm_is_this_correct_yes(timeout=20):
            self.log("Auto: Yes not found — retry supplemental fields then Yes")
            self._set_auto_protection_supplemental_fields(row)
            _pause(1.0)
            self._wait_and_confirm_is_this_correct_yes(timeout=12)
        self._ensure_protection_confirmed()
        self._mark_protection_step("Yes")

        with self._hold_protection_next():
            self._wait_cost_field_stable()
            self._enter_cost_from_csv(row)
            if self._handle_finance_limit_exception():
                self._settle_cost_after_finance_limit(row)
            self._ensure_cost_matches_csv(row)
            self._check_protection_effective_term_error()
            self._ensure_cost_matches_csv(row)

        try:
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed before clicking Protections Next - browser restart needed")
            self._click_auto_protections_next()
            _pause(2.0)
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed after clicking Protections Next - browser restart needed")
            self._wait_page_ready(timeout=30)
        except Exception as e:
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed during Protections Next click - browser restart needed")
            self.log(f"Protections Next click issue: {e}")
            raise

        self._mark_protection_step("Protections Next")
        cleared, pi_note = self._ensure_protection_information_cleared(
            row, log_prefix="after protections: "
        )
        if pi_note:
            policy_note = f"{policy_note}; {pi_note}" if policy_note else pi_note
        if not cleared:
            # The main Protections "Next" click above is a single wait_clickable +
            # robust_click with no selector/JS fallback and no verification it
            # actually advanced the page — if it silently didn't register, the
            # 50s poll in _ensure_protection_information_cleared just idles on
            # the still-showing Cost/Term page the whole time (Protection
            # Information never even appears), which looks identical to a
            # genuinely stuck interstitial. One real retry of that click,
            # cheap and bounded, tells the two apart.
            self.log("after protections: not cleared — retrying Protections Next click once")
            try:
                self._click_auto_protections_next()
            except Exception as e:
                self.log(f"Protections Next retry click issue: {e}")
            _pause(1.5)
            self._wait_page_ready(timeout=20)
            cleared, pi_note2 = self._ensure_protection_information_cleared(
                row, log_prefix="after protections retry: "
            )
            if pi_note2:
                policy_note = f"{policy_note}; {pi_note2}" if policy_note else pi_note2
        if not cleared:
            producer_hint = cell_or_blank(row_get_ci(row, "Policy Number", "policy_number"))
            field_missing = "Producer Code Number not filled" in (policy_note or "")
            if not producer_hint or field_missing:
                retry_label = (
                    "missing producer field retry: "
                    if field_missing and producer_hint
                    else "blank policy retry: "
                )
                self.click_protection_options_next(log_prefix=retry_label)
                _pause(1.0)
                cleared, pi_note3 = self._ensure_protection_information_cleared(
                    row, log_prefix=retry_label
                )
                if pi_note3:
                    policy_note = f"{policy_note}; {pi_note3}" if policy_note else pi_note3
            detail = (
                f"Protection Information not cleared (Policy Number {producer_hint or 'blank'})"
            )
            self._fail_protections_incomplete(row, detail)
        return policy_note


    def _coverage_option_has_visible_text(self, opt) -> bool:
        text = (opt.text or "").strip()
        if not text:
            return False
        if text.lower() in ("select", "choose"):
            return False
        return True

    def _coverage_dropdown_has_real_options(self, select_el) -> bool:
        """True when at least one option has non-empty visible text (skip blank placeholder row)."""
        try:
            for o in Select(select_el).options:
                if self._coverage_option_has_visible_text(o):
                    return True
        except Exception:
            pass
        return False

    def _read_coverage_dropdown_selection(self, select_el) -> str:
        try:
            t = (Select(select_el).first_selected_option.text or "").strip()
            if t and t.lower() not in ("select", "choose"):
                return t
        except Exception:
            pass
        return ""

    def _find_visible_coverage_dropdown(self, timeout: float = 20):
        """Wait for select.coverage-names-select with at least one non-empty text option."""
        d = self.driver
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.check_abort()
            for sel in (
                "select.coverage-names-select.combox",
                "select.coverage-names-select",
            ):
                try:
                    for el in d.find_elements(By.CSS_SELECTOR, sel):
                        try:
                            if not el.is_displayed():
                                continue
                        except Exception:
                            continue
                        if self._coverage_dropdown_has_real_options(el):
                            return el
                except Exception:
                    continue
            _pause(0.35)
        return None

    def _select_coverage_dropdown(self, row, timeout: float = 20) -> bool:
        """Fill Coverage_DropDown via select_first_nonempty_option. Returns True when selection has text."""
        if self.mode != "home":
            return False

        d = self.driver
        for sel in ("select.coverage-names-select.combox", "select.coverage-names-select"):
            for el in d.find_elements(By.CSS_SELECTOR, sel):
                try:
                    if el.is_displayed():
                        cur = self._read_coverage_dropdown_selection(el)
                        if cur:
                            self.log(f"Coverage_DropDown already set: {cur}")
                            return True
                except Exception:
                    continue

        cov_sel_el = self._find_visible_coverage_dropdown(timeout=timeout)
        if cov_sel_el is None:
            self.log(
                "Coverage_DropDown not ready (no non-empty option within wait) — "
                "will retry after Term if needed."
            )
            return False

        picked = select_first_nonempty_option(cov_sel_el)
        if not picked:
            picked = self._read_coverage_dropdown_selection(cov_sel_el)

        _dispatch_change_and_blur(d, cov_sel_el)
        _pause(0.4)

        verified = self._read_coverage_dropdown_selection(cov_sel_el) or (picked or "")
        if not verified:
            picked = select_first_nonempty_option(cov_sel_el)
            if picked:
                _dispatch_change_and_blur(d, cov_sel_el)
                _pause(0.4)
                verified = self._read_coverage_dropdown_selection(cov_sel_el) or picked

        if not verified:
            extra = self._collect_privatecompany2_diagnostics("coverage")
            detail = f"; {extra[0]}" if extra else ""
            self._fail_conversion(
                "coverage_dropdown",
                "Coverage_DropDown required but no non-empty option could be selected"
                f"{detail}",
            )

        self.log(f"Coverage_DropDown selected: {verified} (first non-empty option)")
        _pause(1.0)
        return True

    def _select_home_deductible(self, row) -> None:
        """Fill Deductible when select.coverage-deductible-select is present with options.

        CSV Deductible matched when possible (any money format); otherwise first option.
        Options often appear only after Coverage + Term (React), so wait briefly.
        """
        d = self.driver
        csv_ded = str(row_get_ci(row, "Deductible", "deductible") or "").strip()
        deadline = time.time() + 12
        last_err = None
        while time.time() < deadline:
            self.check_abort()
            try:
                els = d.find_elements(By.CSS_SELECTOR, "select.coverage-deductible-select.combox")
                if not els:
                    els = d.find_elements(By.CSS_SELECTOR, "select.coverage-deductible-select")
                for el in els:
                    try:
                        if not el.is_displayed():
                            continue
                    except Exception:
                        continue
                    # Need at least one real option besides blank
                    opts = Select(el).options
                    real = [
                        o
                        for o in opts
                        if ((o.text or "").strip() or (o.get_attribute("value") or "").strip())
                        and (o.text or "").strip().lower() not in ("select", "choose", "")
                    ]
                    if not real:
                        continue
                    # Already selected a real value?
                    try:
                        cur = (Select(el).first_selected_option.text or "").strip()
                        if cur and cur.lower() not in ("select", "choose"):
                            self.log(f"Deductible already set: {cur}")
                            return
                    except Exception:
                        pass
                    chosen = pick_deductible_option(el, csv_ded)
                    if chosen:
                        _dispatch_change_and_blur(d, el)
                        self.log(
                            f"Deductible selected: {chosen}"
                            + (f" (from CSV '{csv_ded}')" if csv_ded else " (first option)")
                        )
                        _pause(0.8)
                        return
            except Exception as e:
                last_err = e
            time.sleep(0.35)

        # Soft skip when protection has no deductible UI (Homeplan 1/Homeplan 2 use_deductible:false)
        msg = f"No deductible dropdown/options after wait"
        if last_err:
            msg += f" ({last_err})"
        self.log(msg)

    def choose_protection_coverage_term_home(self, row) -> None:
        self.check_abort()
        self._last_protection_step = ""
        d = self.driver
        prot_sel = self.wait_present(By.CSS_SELECTOR, "select.combox.label-select", timeout=25)
        wanted = str(row_get_ci(row, *PROTECTION_HEADERS) or "").strip()
        options = [
            (o.text or "").strip()
            for o in Select(prot_sel).options
            if (o.text or "").strip()
        ]
        match = pick_matching_protection_label(wanted, options)
        if not match:
            msg = format_plan_unavailable_message(wanted, None, options)
            self.log(f"FS-B33 {msg}")
            raise ConversionFailure(PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE, msg)
        picked = pick_from_dropdown_by_text_like(prot_sel, match, fallbacks=None)
        if not protection_selection_matches_csv(wanted, picked):
            msg = format_plan_unavailable_message(wanted, picked, options)
            self.log(f"FS-B33 {msg}")
            raise ConversionFailure(PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE, msg)
        self.log(f"Protection selected: {picked}")
        self._mark_protection_step("Protection")
        _pause(1.0)

        # Home-only — Auto uses choose_protection_term_cost_auto (no Coverage dropdown).
        coverage_filled = self._select_coverage_dropdown(row, timeout=20)
        if coverage_filled:
            self._mark_protection_step("Coverage")

        try:
            term_el = self.wait_present(By.CSS_SELECTOR, "select.combox.special-terms", timeout=20)
            term_raw = str(row.get("Term", "36"))
            m = re.search(r"\d+", term_raw)
            months = m.group(0) if m else "36"
            term_targets = [f"{months} months", f"{months} Month", months]
            if months in ("35", "36"):
                alt = "36" if months == "35" else "35"
                term_targets.extend([f"{alt} months", f"{alt} Month", alt])
            term_picked = None
            for target in term_targets:
                try:
                    Select(term_el).select_by_visible_text(target)
                    term_picked = target
                    break
                except Exception:
                    term_picked = pick_from_dropdown_by_text_like(term_el, target, fallbacks=(target,))
                    if term_picked:
                        break
            if term_picked:
                self.log(f"Term selected: {term_picked}")
                self._mark_protection_step("Term")
            else:
                self.log(f"Term select issue: could not match {months} months (tried 35/36 fallback)")
            _dispatch_change_and_blur(d, term_el)
            _pause_at_least(1.5, 1.2)
        except Exception as e:
            self.log(f"Term select issue: {e}")

        if not coverage_filled:
            self.log(
                "Home: retrying Coverage_DropDown after Term "
                "(non-empty options may load late for Homeplan 3/Homeplan 4)…"
            )
            coverage_filled = self._select_coverage_dropdown(row, timeout=15)
            if coverage_filled:
                self._mark_protection_step("Coverage")

        # Deductible appears for Homeplan 3 / Homeplan 4 / Electronics (and anytime the select has options)
        self._select_home_deductible(row)

        # Coverage Start Date must be set BEFORE "Is this correct?" Yes appears
        self._set_coverage_start_date_home(row)
        self._mark_protection_step("Coverage Start Date")
        _pause(1.2)

        self.log("Home: waiting for 'Is this correct?' Yes (after Coverage Start Date)…")
        if not self._wait_and_confirm_is_this_correct_yes(timeout=20):
            self.log("Home: Yes not found — retry Coverage Start Date then Yes")
            self._set_coverage_start_date_home(row)
            _pause(1.5)
            self._wait_and_confirm_is_this_correct_yes(timeout=12)
        self._ensure_protection_confirmed()
        self._mark_protection_step("Yes")
        _pause(0.8)

        with self._hold_protection_next():
            self._wait_cost_field_stable()
            try:
                self._enter_cost_from_csv(row)
            except Exception as e:
                self.log(f"Cost input issue: {e}")
                self._wait_and_confirm_is_this_correct_yes(timeout=10)
                _pause(0.6)
                self._wait_cost_field_stable()
                self._enter_cost_from_csv(row)

            if self._handle_finance_limit_exception():
                self._settle_cost_after_finance_limit(row)
            self._ensure_cost_matches_csv(row)
            self._mark_protection_step("Cost")

        try:
            next_btn = self.wait_clickable(
                By.CSS_SELECTOR, "button.right.validate.select-protections-input[name='commit']", timeout=10
            )
            robust_click(d, next_btn)
        except Exception as e:
            self.log(f"Protections Next click issue: {e}")
            try:
                btn = d.find_element(By.ID, "protection_options_next")
                d.execute_script("arguments[0].click();", btn)
            except Exception as e2:
                self.log(f"Protections Next JS click fallback failed: {e2}")

        _pause(1.2)
        try:
            must = d.find_elements(
                By.XPATH,
                "//div[contains(@class,'price')]//small[contains(@class,'error') and contains(.,'must be set')]",
            )
            if any(m.is_displayed() for m in must):
                self.log("Home protections still show Cost 'must be set' → repair and Next again")
                with self._hold_protection_next():
                    self._set_coverage_start_date_home(row)
                    self._wait_and_confirm_is_this_correct_yes(timeout=10)
                    self._wait_cost_field_stable()
                    self._ensure_cost_matches_csv(row)
                self.click_protection_options_next()
        except Exception as e:
            self.log(f"Home post-Next cost repair skipped: {e}")
        self._mark_protection_step("Protections Next")


    def _read_payment_schedule_fields(self) -> dict[str, str]:
        """FS-B28: scrape payment schedule inputs before Submit."""
        d = self.driver

        def _val(el_id: str) -> str:
            try:
                el = d.find_element(By.ID, el_id)
                return (el.get_attribute("value") or el.text or "").strip()
            except Exception:
                return ""

        return {
            "quote_term": _val("quote_term"),
            "quote_monthly_payment": _val("quote_monthly_payment"),
            "quote_payment_amount": _val("quote_payment_amount"),
        }

    def _read_applied_payment_schedule_fields(self) -> dict[str, str]:
        """FS-B33: scrape applied slider / Loan Information Custom amounts."""
        try:
            scraped = self.driver.execute_script(APPLIED_PAYMENT_SCHEDULE_SCRAPE_JS) or {}
        except Exception as e:
            self.log(f"FS-B33 applied schedule scrape failed: {e}")
            return {}
        return {str(k): str(v or "").strip() for k, v in dict(scraped).items()}

    def _assert_applied_payment_schedule_matches_csv(self, row) -> None:
        """FS-B33: skip if PrivateCompany2 applied term/monthly ≠ sheet (do not Submit)."""
        fields = self._read_applied_payment_schedule_fields()
        term_applied = preferred_applied_schedule_term(
            fields.get("term_custom"),
            fields.get("quote_term_slider"),
            fields.get("quote_term_hidden"),
        )
        monthly_applied = preferred_applied_schedule_monthly(
            fields.get("monthly_custom"),
            fields.get("quote_monthly_slider"),
        )
        err = validate_applied_payment_schedule(
            row,
            term_applied=term_applied,
            monthly_applied=monthly_applied,
        )
        if err:
            self.log(f"FS-B33 payment schedule recast: {err}")
            raise ConversionFailure(PRIVATECOMPANY2_SCHEDULE_RECAST_ERROR_TYPE, err)

    def _assert_payment_schedule_matches_csv(self, row) -> None:
        """FS-B28: fail row if PrivateCompany2 term/monthly ≠ CSV before schedule Submit."""
        fields = self._read_payment_schedule_fields()
        err = validate_payment_schedule_readback(
            row,
            term_seen=fields.get("quote_term"),
            monthly_seen=fields.get("quote_monthly_payment"),
        )
        if err:
            self.log(f"FS-B28 payment schedule verify failed: {err}")
            raise ConversionFailure(PAYMENT_SCHEDULE_MISMATCH_ERROR_TYPE, err)

    def _ensure_quote_term_matches_csv(self, row) -> None:
        """Set `#quote_term` to plan-aware finance months when PrivateCompany2 shows wrong value."""
        expected = str(expected_payment_schedule_finance_months(row))
        d = self.driver
        try:
            lt = self.wait_present(By.ID, "quote_term", timeout=20)
        except Exception as e:
            self.log(f"FS-B28: quote_term field not found: {e}")
            return
        current = (lt.get_attribute("value") or "").strip()
        if current == expected:
            return
        self.log(f"FS-B28: correcting quote_term {current!r} → {expected}")
        lt.click()
        lt.send_keys(Keys.CONTROL, "a")
        lt.send_keys(Keys.DELETE)
        lt.send_keys(expected)
        _pause(0.3)
        seen = (lt.get_attribute("value") or "").strip()
        if seen != expected:
            self.log(
                f"FS-B28: quote_term did not stick {seen!r} (wanted {expected}); "
                "FS-B33 will skip if applied term also mismatches the sheet"
            )
            return

    def _dismiss_first_payment_adjustment_modal(self) -> bool:
        d = self.driver
        try:
            modal = WebDriverWait(d, 2).until(
                EC.visibility_of_element_located((By.ID, "modal-first-payment-date-adjustment"))
            )
            if modal.is_displayed():
                self.log("First payment adjustment modal detected — closing it (×)")
                try:
                    close_x = modal.find_element(By.CSS_SELECTOR, "a.close-reveal-modal")
                    robust_click(d, close_x)
                    _pause(0.6)
                    return True
                except Exception as e:
                    self.log(f"Could not click × on first-payment modal: {e}")
        except TimeoutException:
            pass
        return False

    def set_payment_day_and_validate_term(self, row) -> None:
        d = self.driver
        if not self._check_chrome_alive():
            raise RuntimeError("Chrome crashed before payment day selection - browser restart needed")
        self._wait_page_ready(timeout=30)
        _pause(1.5)
        if self.mode == "auto":
            cleared, _pi_note = self._ensure_protection_information_cleared(
                row, log_prefix="before payment schedule: "
            )
            if not cleared and self._has_protection_information():
                producer_hint = str(row_get_ci(row, "Policy Number", "policy_number") or "").strip()
                self._fail_protections_incomplete(
                    row,
                    f"Still on Protection Information before payment schedule"
                    + (f" (Policy Number {producer_hint})" if producer_hint else ""),
                )
        try:
            pd_sel = self.wait_present(By.ID, "quote_first_payment_date", timeout=20)
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed while waiting for payment day select - browser restart needed")
            choose_payment_date(pd_sel, row.get("Payment Day", ""))
            _dispatch_change_and_blur(d, pd_sel)
            _pause(0.5)
        except Exception as e:
            if not self._check_chrome_alive():
                raise RuntimeError("Chrome crashed during payment day selection - browser restart needed")
            self.log(f"Payment Day select issue: {e}")
            if isinstance(e, TimeoutException):
                if self._has_protection_information():
                    producer_hint = str(row_get_ci(row, "Policy Number", "policy_number") or "").strip()
                    self._fail_protections_incomplete(
                        row,
                        "Timed out waiting for payment schedule — still on Protection Information"
                        + (f" (Policy Number {producer_hint})" if producer_hint else ""),
                    )
                if self.mode == "home":
                    last, blocking = self._protections_step_state()
                    block = "; ".join(blocking) if blocking else "payment schedule never appeared"
                    self._fail_conversion(
                        "protections_incomplete",
                        f"Payment schedule never appeared; last OK: {last}; blocking: {block}",
                    )
            raise

        self._ensure_quote_term_matches_csv(row)
        _pause(1.5)
        self._assert_applied_payment_schedule_matches_csv(row)
        self._assert_payment_schedule_matches_csv(row)

        if self.mode == "auto":
            self._dismiss_first_payment_adjustment_modal()
            self._ensure_quote_term_matches_csv(row)
            _pause(1.0)
            self._assert_applied_payment_schedule_matches_csv(row)
            self._assert_payment_schedule_matches_csv(row)
        try:
            submit_btn = self.wait_clickable(
                By.CSS_SELECTOR, "div.submit input.right.orange-btn[value='Submit']", timeout=15
            )
            robust_click(d, submit_btn)
            _pause(1.0)
        except Exception as e:
            self.log(f"Intermediate Submit click issue: {e}")

        if self.mode == "auto" and self._dismiss_first_payment_adjustment_modal():
            self._ensure_quote_term_matches_csv(row)
            _pause(1.0)
            self._assert_applied_payment_schedule_matches_csv(row)
            self._assert_payment_schedule_matches_csv(row)
            try:
                submit_btn = self.wait_clickable(
                    By.CSS_SELECTOR, "div.submit input.right.orange-btn[value='Submit']", timeout=10
                )
                robust_click(d, submit_btn)
                _pause(1.0)
            except Exception as e:
                self.log(f"Retry Submit after closing first-payment modal failed: {e}")

    def select_payment_date_and_submit_home(self, row) -> None:
        """Home equivalent of post-protections payment day."""
        self.set_payment_day_and_validate_term(row)

    # --- contact + payment ------------------------------------------------

    def fill_contact_and_next(self, row) -> tuple[str, dict | None, str]:
        """Fill phone/email; return (email used, optional fallback alert, producer-code note)."""
        policy_note = ""
        d = self.driver

        cell = only_digits(row.get("Cell Phone", ""))
        email_el = self.wait_present(By.ID, "quote_customer_attributes_cell_number", timeout=25)
        try:  # popup guard layer 2: log (log_only) / block (enforce) if PrivateCompany2 pre-filled another person
            self._guard_check_contact_prefill(row, email_el)
        except ConversionFailure:
            raise
        except Exception as _pg_err:
            if self._guard_mode() == "enforce":
                raise
            self.log(f"[popup-guard] prefill check error (ignored in {self._guard_mode()}): {_pg_err}")
        email_el.clear()
        email_el.send_keys(cell)

        csv_email = str(row.get("Email", "") or "").strip()
        custom_email = self._generate_custom_email(row)
        had_csv_email = bool(csv_email and csv_email.lower() not in ("", "nan", "none", "null"))
        fallback_alert: dict | None = None
        if not had_csv_email:
            self.log(f"No email in CSV → using custom email: {custom_email}")
            used = custom_email
        else:
            used = csv_email
        self._force_set_email(used)

        try:
            lbl = d.find_element(By.XPATH, "//label[@for='paper_statement_false']")
            robust_click(d, lbl)
            _pause(0.3)
        except Exception:
            pass

        try:
            next_btn = self.wait_clickable(By.ID, "customer-information-next-btn", timeout=15)
            robust_click(d, next_btn)
        except Exception as e:
            self.log(f"Customer Info Next click issue: {e}")

        _pause(1.5)
        # QoL-N25: example.net first, example.com only if PrivateCompany2 still rejects email.
        while self._check_email_error():
            next_em = next_cell_phone_fallback_email(
                cell,
                current_email=used,
                csv_email=csv_email if had_csv_email else "",
            )
            if not next_em:
                break
            if had_csv_email and fallback_alert is None:
                fallback_alert = {"csv_email": csv_email, "used_email": next_em}
            self.log(f"Email invalid on Customer Info → trying {next_em}")
            used = next_em
            self._force_set_email(used)
            _pause(0.6)
            try:
                next_btn = self.wait_clickable(By.ID, "customer-information-next-btn", timeout=10)
                robust_click(d, next_btn)
                self.log(f"✓ Clicked Next again after {next_em}")
            except Exception as e:
                self.log(f"Could not click Next again: {e}")
            _pause(1.2)

        if self._check_email_error():
            self._fail_conversion("email_invalid", self._email_error_text())
        self.log(f"[popup-guard] privatecompany2_customer_id_after_contact='{self._read_customer_id_hint() or 'n/a'}'")  # PROPOSAL

        if self.mode != "auto":
            self._wait_and_handle_cell_phone_authorization(timeout=12)
            prot = self._advance_protection_information_home_if_present(
                row, log_prefix="after contact: "
            )
            if prot:
                policy_note = prot
        else:
            for _ in range(10):
                try:
                    if self._has_protection_information():
                        policy_note = self._advance_protection_information_page(row)
                        break
                except Exception:
                    pass
                _pause(0.3)
        if not self._contact_step_advanced():
            self._recover_customer_information_stuck(row, allow_refresh=True)
            if self.mode != "auto":
                prot = self._advance_protection_information_home_if_present(
                    row, log_prefix="after contact recovery: "
                )
                if prot:
                    policy_note = f"{policy_note}; {prot}" if policy_note else prot
            else:
                for _ in range(10):
                    try:
                        if self._has_protection_information():
                            extra = self._advance_protection_information_page(row)
                            if extra:
                                policy_note = f"{policy_note}; {extra}" if policy_note else extra
                            break
                    except Exception:
                        pass
                    _pause(0.3)
        return used, fallback_alert, policy_note

    def _cell_phone_auth_modal_open(self) -> bool:
        d = self.driver
        for mid in (
            "modal-mobile-phone-verification-quote",
            "modal-mobile-phone-verification",
        ):
            try:
                for m in d.find_elements(By.ID, mid):
                    classes = (m.get_attribute("class") or "").lower()
                    style = (m.get_attribute("style") or "").replace(" ", "").lower()
                    if "open" in classes.split() or (
                        m.is_displayed() and "display:none" not in style and "visibility:hidden" not in style
                    ):
                        # Prefer explicit open / visible with title
                        if m.is_displayed() or "open" in classes.split():
                            return True
            except Exception:
                continue
        try:
            for h in d.find_elements(By.XPATH, "//h2[normalize-space()='Cell Phone Authorization']"):
                if h.is_displayed():
                    return True
        except Exception:
            pass
        return False

    def _handle_cell_phone_authorization_modal(self) -> bool:
        """Skip Verification checkbox → Submit on Cell Phone Authorization modal."""
        d = self.driver
        if not self._cell_phone_auth_modal_open():
            return False

        self.log("Cell Phone Authorization modal open → checking Skip Verification")
        _pause(0.6)

        # Check Skip Verification (Foundation custom checkbox)
        try:
            skip_cb = d.find_element(By.ID, "skip_mobile_phone_verification")
            if not skip_cb.is_selected():
                strategies = [
                    "//label[@for='skip_mobile_phone_verification']//span[@class='checkbox' and @tabindex='0']",
                    "//label[@for='skip_mobile_phone_verification']//span[contains(@class,'checkbox')]",
                    "//div[contains(@class,'skip-cell-phone-verification')]//span[@class='checkbox']",
                    "//label[@for='skip_mobile_phone_verification']",
                    "//label[contains(.,'Skip Verification')]",
                ]
                clicked = False
                for xp in strategies:
                    try:
                        for el in d.find_elements(By.XPATH, xp):
                            if not el.is_displayed():
                                continue
                            d.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
                            robust_click(d, el)
                            _pause(0.5)
                            skip_cb = d.find_element(By.ID, "skip_mobile_phone_verification")
                            if skip_cb.is_selected():
                                clicked = True
                                break
                        if clicked:
                            break
                    except Exception:
                        continue
                if not clicked:
                    d.execute_script(
                        "arguments[0].checked = true;"
                        "arguments[0].dispatchEvent(new Event('change', {bubbles:true}));"
                        "arguments[0].dispatchEvent(new Event('click', {bubbles:true}));",
                        skip_cb,
                    )
                    _pause(0.4)
            self.log("✓ Skip Verification checked")
        except Exception as e:
            self.log(f"Skip Verification checkbox issue: {e}")
            return False

        # Submit (not Cancel)
        try:
            submit = d.find_element(By.ID, "verify-code-submit")
            d.execute_script("arguments[0].scrollIntoView({block:'center'});", submit)
            robust_click(d, submit)
            self.log("✓ Submitted Cell Phone Authorization (Skip Verification)")
            _pause(1.0)
        except Exception as e:
            self.log(f"verify-code-submit click issue: {e}")
            try:
                submit = d.find_element(
                    By.CSS_SELECTOR,
                    "#modal-mobile-phone-verification-quote input[type='submit'][value='Submit'], "
                    "#verify-mobile-phone-code-form input#verify-code-submit",
                )
                robust_click(d, submit)
                self.log("✓ Submitted Cell Phone Authorization (fallback Submit)")
                _pause(1.0)
            except Exception as e2:
                self.log(f"Could not Submit phone verification modal: {e2}")
                return False

        # Secondary confirm modal (older flow)
        try:
            confirm = d.find_elements(By.ID, "modal-mobile-phone-verification-skip-confirmation")
            for m in confirm:
                if not m.is_displayed():
                    continue
                yes = m.find_elements(By.CSS_SELECTOR, "button.yes, button.orange-btn")
                if not yes:
                    yes = m.find_elements(By.XPATH, ".//button[contains(.,'Yes') or contains(.,'OK') or contains(.,'Confirm')]")
                if yes:
                    robust_click(d, yes[0])
                    self.log("✓ Confirmed Skip Verification secondary modal")
                    _pause(0.6)
        except Exception:
            pass
        return True

    def _wait_and_handle_cell_phone_authorization(self, timeout: float = 10) -> bool:
        end = time.time() + timeout
        handled = False
        while time.time() < end:
            if self._cell_phone_auth_modal_open():
                handled = self._handle_cell_phone_authorization_modal() or handled
                _pause(0.8)
                if not self._cell_phone_auth_modal_open():
                    return True
            else:
                if handled:
                    return True
                _pause(0.5)
        return handled

    def _maybe_skip_phone_verification(self) -> None:
        """V4 auto: skip phone verification after finalize; home uses cell-phone auth helper."""
        if self.mode != "auto":
            try:
                self._wait_and_handle_cell_phone_authorization(timeout=8)
            except Exception as e:
                self.log(f"Phone verification flow issue: {e}")
            return
        d = self.driver
        try:
            self.wait_visible(By.ID, "modal-mobile-phone-verification-quote", timeout=25)
            try:
                skip_checkbox = self.wait_clickable(By.ID, "skip_mobile_phone_verification", timeout=10)
                if not skip_checkbox.is_selected():
                    robust_click(d, skip_checkbox)
            except Exception:
                try:
                    skip_span = self.wait_clickable(
                        By.XPATH,
                        "//div[contains(@class,'skip-cell-phone-verification')]"
                        "//span[@class='checkbox' and @tabindex='0']",
                        timeout=10,
                    )
                    robust_click(d, skip_span)
                except Exception as e:
                    self.log(f"Skip checkbox fallback failed: {e}")
            submit_btn = self.wait_clickable(By.ID, "verify-code-submit", timeout=15)
            robust_click(d, submit_btn)
            self.wait_visible(By.ID, "modal-mobile-phone-verification-skip-confirmation", timeout=25)
            ok_btn = self.wait_clickable(
                By.XPATH,
                "//div[@id='modal-mobile-phone-verification-skip-confirmation']//button[contains(@class,'yes')]",
                timeout=15,
            )
            robust_click(d, ok_btn)
            self.log("Waiting for Thank You confirmation…")
            WebDriverWait(d, 40).until(
                EC.presence_of_element_located(
                    (By.XPATH, "//h1[contains(normalize-space(),'Thank you!')]")
                )
            )
            self.log("Thank You page detected.")
        except TimeoutException:
            self.log("Phone verification modals did not appear (likely bypassed).")
        except Exception as e:
            self.log(f"Phone verification flow issue: {e}")

    def _find_producer_code_input_on_pi(self, deadline: float | None = None):
        """Locate Producer Code / Policy Number input on Protection Information."""
        d = self.driver
        input_el = None
        end = deadline if deadline is not None else time.time() + 30
        selectors = (
            "input[id$='_Producer_Code_Number']",
            "input[id*='Producer_Code']",
            "input[id*='Policy_Number']",
            "input[name*='Producer Code Number']",
            "input[name*='Policy Number']",
        )
        xpath_selectors = (
            "//label[contains(normalize-space(),'Producer Code Number')]/following::input[1]",
            "//label[contains(normalize-space(),'Policy Number')]/following::input[1]",
            "//input[contains(@name,'Producer Code')]",
            "//h2[normalize-space()='Protection Information']/following::input[@type='text' or not(@type)][1]",
        )
        while time.time() < end and input_el is None:
            self.check_abort()
            for sel in selectors:
                try:
                    for el in d.find_elements(By.CSS_SELECTOR, sel):
                        try:
                            if el.is_displayed() and el.is_enabled():
                                input_el = el
                                break
                        except Exception:
                            continue
                except Exception:
                    continue
                if input_el is not None:
                    break
            if input_el is None:
                for xp in xpath_selectors:
                    try:
                        for el in d.find_elements(By.XPATH, xp):
                            try:
                                if el.is_displayed() and el.is_enabled():
                                    input_el = el
                                    break
                            except Exception:
                                continue
                    except Exception:
                        continue
                    if input_el is not None:
                        break
            if input_el is None:
                _pause(0.5)
        return input_el

    def _enter_producer_code_number_auto(self, row) -> str:
        """Type CSV Policy Number into Producer Code Number on Protection Information (Auto only).

        Returns a notes fragment when Policy Number is blank, field missing, or value did not stick.
        """
        raw = cell_or_blank(row_get_ci(row, "Policy Number", "policy_number"))
        if not raw:
            self.log("Policy Number blank/zero — skip Producer Code, Next only.")
            return ""

        if self._has_protection_information():
            try:
                self._wait_page_ready(timeout=8)
            except Exception:
                pass
            _pause(0.4)

        d = self.driver
        input_el = self._find_producer_code_input_on_pi(deadline=time.time() + 30)

        if input_el is None:
            self.log("Producer Code Number field not found on Protection Information — Policy Number not typed.")
            return "Producer Code Number not filled"

        try:
            d.execute_script("arguments[0].scrollIntoView({block:'center'});", input_el)
            _pause(0.3)
            set_input_exact(input_el, raw, d)
            _pause(0.4)
            readback = str(input_el.get_attribute("value") or "").strip()
            if readback != raw:
                set_input_exact(input_el, raw, d)
                _pause(0.3)
                readback = str(input_el.get_attribute("value") or "").strip()
            if readback == raw:
                _dispatch_change_and_blur(d, input_el)
                self.log(f"Producer Code Number set from Policy Number: {raw}")
                return f"Producer Code Number: {raw}"
            self.log(
                f"Producer Code Number readback mismatch (wanted {raw!r}, got {readback!r})"
            )
            return "Producer Code Number not filled"
        except Exception as e:
            self.log(f"Producer Code Number input issue: {e}")
            return "Producer Code Number not filled"

    def _thank_you_visible(self) -> bool:
        try:
            for el in self.driver.find_elements(
                By.XPATH, "//h1[contains(normalize-space(),'Thank you!')]"
            ):
                if el.is_displayed():
                    return True
        except Exception:
            pass
        return False

    def _payment_submission_verified(self) -> bool:
        """True when Finalize likely succeeded — Thank You page or payment form cleared."""
        if self._thank_you_visible():
            return True
        d = self.driver
        try:
            finalize_btns = d.find_elements(By.ID, "finalize-button")
            if not any(b.is_displayed() for b in finalize_btns):
                return True
            card_fields = d.find_elements(By.ID, "automatic_payment_method_form_payment_card_number")
            if card_fields and not any(f.is_displayed() for f in card_fields):
                return True
            ach_fields = d.find_elements(
                By.ID, "automatic_payment_method_form_bank_transfer_account_number"
            )
            if ach_fields and not any(f.is_displayed() for f in ach_fields):
                return True
            provide_later = d.find_elements(By.ID, "payment_method_check1")
            if not any(p.is_displayed() for p in provide_later):
                return True
        except Exception:
            pass
        return False

    def _wait_payment_submission_verified(
        self, timeout: float = PAYMENT_SUBMIT_VERIFY_SEC
    ) -> bool:
        """Poll after Finalize instead of sampling once."""
        start = time.monotonic()
        while True:
            if self._payment_submission_verified():
                waited = time.monotonic() - start
                if waited >= 1.0:
                    self.log(f"Payment confirmed after Finalize ({waited:.1f}s)")
                return True
            if time.monotonic() - start >= timeout:
                return False
            _pause(0.5)

    def _element_shown(self, el) -> bool:
        try:
            if not el.is_displayed():
                return False
            return bool(
                self.driver.execute_script(
                    "var r=arguments[0].getBoundingClientRect();"
                    "var s=window.getComputedStyle(arguments[0]);"
                    "return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none';",
                    el,
                )
            )
        except Exception:
            return False

    def _payment_step_controls_present(self) -> bool:
        """Single-shot check — payment / Plaid controls on screen."""
        d = getattr(self, "driver", None)
        if d is None:
            return False
        if self._automatic_payment_form_visible():
            return True
        try:
            for el_id in (
                "plaid-integration-add-payment-method-manually",
                "payment_method_check1",
                "payment_method_bank1",
                "finalize-button",
            ):
                for el in d.find_elements(By.ID, el_id):
                    if self._element_shown(el):
                        return True
        except Exception:
            pass
        return False

    def _click_by_selectors(
        self, selectors: tuple[tuple[str, str], ...], log_label: str, timeout: float = 12
    ) -> bool:
        d = self.driver
        last_err: Exception | None = None
        for by, sel in selectors:
            try:
                btn = self.wait_clickable(by, sel, timeout=timeout)
                d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
                _pause(0.2)
                robust_click(d, btn)
                self.log(log_label)
                _pause(0.4)
                return True
            except Exception as e:
                last_err = e
        for by, sel in selectors:
            try:
                for btn in d.find_elements(by, sel):
                    try:
                        if not self._element_shown(btn):
                            continue
                    except Exception:
                        continue
                    d.execute_script("arguments[0].scrollIntoView({block:'center'});", btn)
                    _pause(0.2)
                    d.execute_script("arguments[0].click();", btn)
                    self.log(f"{log_label} (JS)")
                    _pause(0.4)
                    return True
            except Exception as e:
                last_err = e
        self.log(f"{log_label} failed: {last_err}")
        return False

    def _click_payment_radio_with_retry(
        self,
        selectors: tuple[tuple[str, str], ...],
        log_label: str,
        form_ready_fn,
        form_was_confirmed: bool,
        timeout: float = 15,
        retry_wait: float = 8.0,
    ) -> bool:
        """Click a payment-method radio. If the payment form was never
        confirmed ready before this call (the Plaid-modal fallback path —
        see _open_payment_form_if_needed), a missed first attempt gets one
        real retry: wait for the form to actually render, then try again.
        The already-working fast path (form confirmed ready) is untouched —
        no extra latency when there was nothing risky about this attempt."""
        if self._click_by_selectors(selectors, log_label, timeout=timeout):
            return True
        retry_label = (
            "form not confirmed before radio"
            if not form_was_confirmed
            else "radio not clickable on first attempt"
        )
        self.log(f"{log_label}: {retry_label} — waiting for form and retrying once")
        end = time.time() + retry_wait
        while time.time() < end:
            self.check_abort()
            if form_ready_fn():
                break
            _pause(0.3)
        return self._click_by_selectors(selectors, log_label, timeout=timeout)

    def _plaid_manual_link_visible(self) -> bool:
        try:
            for el in self.driver.find_elements(
                By.ID, "plaid-integration-add-payment-method-manually"
            ):
                if self._element_shown(el):
                    return True
        except Exception:
            pass
        return False

    def _plaid_warning_modal_visible(self) -> bool:
        """True when the PrivateCompany2 Plaid WARNING overlay (ADD MANUAL / SEND PLAID) is on screen."""
        d = getattr(self, "driver", None)
        if d is None:
            return False
        try:
            for el_id in (
                "modal-add-payment-method-manually-confirmation",
                "modal-add-payment-method-manually-button",
            ):
                for el in d.find_elements(By.ID, el_id):
                    if self._element_shown(el):
                        return True
            xpath = (
                "//*[self::button or self::a][contains(translate(normalize-space(.),"
                " 'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),"
                " 'add manual payment method') or contains(translate(normalize-space(.),"
                " 'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),"
                " 'send plaid')]"
            )
            for el in d.find_elements(By.XPATH, xpath):
                if self._element_shown(el):
                    return True
        except Exception:
            return False
        return False

    def _plaid_add_manual_confirm_selectors(self) -> tuple[tuple[str, str], ...]:
        return (
            (By.ID, "modal-add-payment-method-manually-button"),
            (By.CSS_SELECTOR, "button#modal-add-payment-method-manually-button"),
            (
                By.XPATH,
                "//button[contains(translate(normalize-space(.),"
                " 'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),"
                " 'add manual payment method')]",
            ),
            (
                By.XPATH,
                "//a[contains(translate(normalize-space(.),"
                " 'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),"
                " 'add manual payment method')]",
            ),
        )

    def _click_plaid_add_manual_confirm(self) -> bool:
        """Click ADD MANUAL PAYMENT METHOD — never SEND PLAID."""
        return self._click_by_selectors(
            self._plaid_add_manual_confirm_selectors(),
            "Payment: clicked 'Add Manual Payment Method'",
            timeout=12,
        )

    def _wait_plaid_warning_modal_gone(self, timeout: float = 18) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.check_abort()
            if not self._plaid_warning_modal_visible():
                return True
            _pause(0.3)
        return not self._plaid_warning_modal_visible()

    def _fail_if_plaid_modal_blocking(self, payment_diag) -> PaymentResult | None:
        """If WARNING overlay is still up, retry confirm once; else return modal failure."""
        if not self._plaid_warning_modal_visible():
            return None
        self.log("Payment: Plaid WARNING modal still open — retrying ADD MANUAL PAYMENT METHOD")
        self._click_plaid_add_manual_confirm()
        self._wait_plaid_warning_modal_gone(timeout=15)
        if self._plaid_warning_modal_visible():
            self.log("Payment: Plaid WARNING modal did not dismiss — failing as modal, not radio")
            return build_payment_failure_result(
                "modal", "plaid_manual_confirm", payment_diag()
            )
        return None

    def _card_form_ready(self) -> bool:
        """True when card number field is visible and enabled (not just radio on Plaid screen)."""
        try:
            for el in self.driver.find_elements(
                By.ID, "automatic_payment_method_form_payment_card_number"
            ):
                if self._element_shown(el) and not el.get_attribute("disabled"):
                    return True
        except Exception:
            pass
        return False

    def _ach_form_ready(self) -> bool:
        """True when ACH routing or account field is visible and enabled."""
        try:
            for el_id in (
                "automatic_payment_method_form_bank_transfer_routing_number",
                "automatic_payment_method_form_bank_transfer_account_number",
            ):
                for el in self.driver.find_elements(By.ID, el_id):
                    if self._element_shown(el) and not el.get_attribute("disabled"):
                        return True
        except Exception:
            pass
        return False

    def _wait_for_ach_form_ready(self, timeout: float = 20) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.check_abort()
            if self._ach_form_ready():
                return True
            _pause(0.3)
        return False

    def _wait_for_card_form_ready(self, timeout: float = 20) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.check_abort()
            if self._card_form_ready():
                return True
            _pause(0.3)
        return False

    def _automatic_payment_form_visible(self) -> bool:
        """True when card or ACH entry fields are already on screen (Plaid link not needed)."""
        return self._card_form_ready() or self._ach_form_ready()

    def _wait_for_payment_page_ready(self, timeout: float = 40) -> bool:
        """Wait until payment-step controls are visible before Plaid modal flow."""
        end = time.time() + timeout
        while time.time() < end:
            self.check_abort()
            if self._payment_step_controls_present():
                return True
            _pause(0.4)
        return False

    def _open_plaid_manual_payment_modal(self) -> tuple[bool, str]:
        """Open Plaid manual card entry modal. Returns (ok, primary_failure key)."""
        link_selectors = (
            (By.ID, "plaid-integration-add-payment-method-manually"),
            (By.CSS_SELECTOR, "a#plaid-integration-add-payment-method-manually"),
            (By.PARTIAL_LINK_TEXT, "Add payment method manually"),
        )
        link_clicked = self._click_by_selectors(
            link_selectors,
            "Payment: clicked 'Add payment method manually'",
            timeout=20,
        )
        if not link_clicked:
            return False, "plaid_manual_link"
        try:
            self.wait_visible(By.ID, "modal-add-payment-method-manually-confirmation", timeout=12)
            _pause(0.4)
        except Exception as e:
            self.log(f"Plaid confirm modal wait issue: {e} — checking visible WARNING overlay")
        if not self._plaid_warning_modal_visible():
            if self._card_form_ready() or self._ach_form_ready():
                self.log("Payment: card/ACH form already open after add-manually link")
                return True, ""
        clicked = self._click_plaid_add_manual_confirm()
        if not clicked:
            if self._card_form_ready() or self._ach_form_ready():
                if not self._plaid_warning_modal_visible():
                    self.log("Payment: form ready without confirm click")
                    return True, ""
            self.log("Plaid ADD MANUAL PAYMENT METHOD not clicked")
            return False, "plaid_manual_confirm"
        if not self._wait_plaid_warning_modal_gone(timeout=18):
            self.log("Plaid WARNING modal still open after ADD MANUAL PAYMENT METHOD")
            return False, "plaid_manual_confirm"
        return True, ""

    def _card_not_added_note(self, field_errors: list[str], extra: str = "") -> str:
        if field_errors:
            return "card not added — " + "; ".join(field_errors)
        if extra:
            return f"card not added — {extra}"
        return "card not added"

    def _append_card_not_attempted(self, row_notes: list[str], reached_payment: bool) -> None:
        if not reached_payment and "card not attempted" not in row_notes:
            row_notes.append("card not attempted")

    def _open_payment_form_if_needed(self, *, want_ach: bool) -> tuple[bool, str]:
        """Returns (form_ready, primary_failure). primary_failure is set when
        the Plaid WARNING modal blocked opening the form."""
        form_ready_fn = self._ach_form_ready if want_ach else self._card_form_ready
        wait_form = self._wait_for_ach_form_ready if want_ach else self._wait_for_card_form_ready
        auto_flow = self.mode == "auto"
        if auto_flow and form_ready_fn():
            self.log("Payment: form already visible — skipping Plaid add-manually")
            return True, ""
        if (not auto_flow and self._plaid_manual_link_visible()) or not form_ready_fn():
            self.log("Payment: opening Plaid manual entry (add-manually link → confirm modal)")
            modal_ok, modal_failure = self._open_plaid_manual_payment_modal()
            if not modal_ok:
                self.log(f"Manual payment modal issue ({modal_failure})")
                if self._plaid_warning_modal_visible():
                    self.log("Payment: retrying ADD MANUAL PAYMENT METHOD after modal miss")
                    self._click_plaid_add_manual_confirm()
                    self._wait_plaid_warning_modal_gone(timeout=15)
                if self._plaid_warning_modal_visible():
                    return False, modal_failure or "plaid_manual_confirm"
            form_timeout = 20 if want_ach else (25 if auto_flow else 20)
            if wait_form(timeout=form_timeout):
                return True, ""
            if self._plaid_warning_modal_visible():
                return False, "plaid_manual_confirm"
            kind = "ACH" if want_ach else "card"
            radio = "Checking" if want_ach else "credit"
            self.log(f"Payment: {kind} form not enabled after Plaid — trying {radio} radio")
            return False, ""
        self.log("Payment: form ready — skipping Plaid add-manually")
        return True, ""

    def _mailing_checkbox_checked(self, box) -> bool:
        try:
            if box.is_selected():
                return True
        except Exception:
            pass
        try:
            return bool(
                self.driver.execute_script(
                    "return !!(arguments[0].checked || arguments[0].getAttribute('aria-checked')==='true');",
                    box,
                )
            )
        except Exception:
            return False

    def _click_same_as_mailing_address(self) -> bool:
        """Click the Same as mailing address checkbox and verify it is checked."""
        d = self.driver
        label_xpaths = (
            "//label[contains(translate(normalize-space(.), "
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
            "'same as mailing')]",
            "//span[contains(translate(normalize-space(.), "
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), "
            "'same as mailing')]/ancestor::label[1]",
        )
        input_css = (
            "input[id*='same_as_mailing']",
            "input[id*='same_as_customer']",
            "input[name*='same_as_mailing']",
            "input[name*='same_as_customer']",
            "input[id*='use_customer_address']",
            "#automatic_payment_method_form_same_as_mailing_address",
        )
        end = time.time() + 12
        while time.time() < end:
            self.check_abort()
            box = None
            click_el = None
            for css in input_css:
                try:
                    for el in d.find_elements(By.CSS_SELECTOR, css):
                        if self._element_shown(el) or el.get_attribute("type") == "checkbox":
                            box = el
                            break
                    if box is not None:
                        break
                except Exception:
                    continue
            for xp in label_xpaths:
                try:
                    for lab in d.find_elements(By.XPATH, xp):
                        if not self._element_shown(lab):
                            continue
                        click_el = lab
                        for_id = (lab.get_attribute("for") or "").strip()
                        if for_id:
                            found = d.find_elements(By.ID, for_id)
                            if found:
                                box = found[0]
                        if box is None:
                            inner = lab.find_elements(By.CSS_SELECTOR, "input[type='checkbox']")
                            if inner:
                                box = inner[0]
                        break
                    if click_el is not None:
                        break
                except Exception:
                    continue
            if box is not None and self._mailing_checkbox_checked(box):
                self.log("Payment: same as mailing address already checked")
                return True
            target = click_el or box
            if target is None:
                _pause(0.3)
                continue
            try:
                d.execute_script("arguments[0].scrollIntoView({block:'center'});", target)
                _pause(0.2)
                span = None
                if click_el is not None:
                    spans = click_el.find_elements(By.CSS_SELECTOR, "span.checkbox")
                    if spans:
                        span = spans[0]
                robust_click(d, span or target)
                _pause(0.3)
                if box is not None and self._mailing_checkbox_checked(box):
                    self.log("Payment: same as mailing address checked")
                    return True
                if box is not None:
                    d.execute_script(
                        "arguments[0].checked=true;"
                        "arguments[0].dispatchEvent(new Event('click',{bubbles:true}));"
                        "arguments[0].dispatchEvent(new Event('change',{bubbles:true}));",
                        box,
                    )
                    _pause(0.2)
                    if self._mailing_checkbox_checked(box):
                        self.log("Payment: same as mailing address checked (JS)")
                        return True
            except Exception as e:
                self.log(f"Payment: same as mailing click attempt: {e}")
            _pause(0.3)
        self.log("Payment: same as mailing address left unchecked")
        return False

    def _select_payment_frequency_monthly(self) -> bool:
        d = self.driver
        for el_id in (
            "automatic_payment_method_form_payment_frequency",
            "automatic_payment_method_form_frequency",
        ):
            try:
                el = d.find_element(By.ID, el_id)
                if not self._element_shown(el):
                    continue
                Select(el).select_by_visible_text("Monthly")
                d.execute_script(
                    "var e=new Event('change',{bubbles:true}); arguments[0].dispatchEvent(e);",
                    el,
                )
                self.log("Payment: selected Monthly frequency")
                return True
            except Exception:
                try:
                    el = d.find_element(By.ID, el_id)
                    Select(el).select_by_value("monthly")
                    self.log("Payment: selected Monthly frequency (value)")
                    return True
                except Exception:
                    continue
        selectors = (
            (By.XPATH, "//label[contains(normalize-space(.), 'Monthly')]"),
            (By.CSS_SELECTOR, "label[for*='monthly']"),
            (By.ID, "payment_frequency_monthly"),
        )
        return self._click_by_selectors(selectors, "Payment: selected Monthly", timeout=8)

    def _fill_ach_fields_and_finalize(self, row, payment_diag, form_confirmed: bool = True) -> PaymentResult:
        d = self.driver
        auto_flow = self.mode == "auto"
        payment_live_retry = bool(getattr(self, "_payment_live_retry", False))
        bank_radio = (
            (By.XPATH, "//label[@for='payment_method_bank1']"),
            (By.CSS_SELECTOR, "label[for='payment_method_bank1']"),
            (By.ID, "payment_method_bank1"),
        )
        ach_radio_timeout = 25 if payment_live_retry else (20 if auto_flow else 15)
        ach_retry_wait = 12.0 if payment_live_retry else 8.0
        modal_block = self._fail_if_plaid_modal_blocking(payment_diag)
        if modal_block is not None:
            return modal_block
        if not self._click_payment_radio_with_retry(
            bank_radio,
            "Payment: selected Checking Account",
            form_ready_fn=self._ach_form_ready,
            form_was_confirmed=form_confirmed,
            timeout=ach_radio_timeout,
            retry_wait=ach_retry_wait,
        ):
            diag = payment_diag()
            recovered, rec_note = self._recover_payment_blockers(row, diag)
            if rec_note:
                self.log(rec_note)
            if recovered and self._click_payment_radio_with_retry(
                bank_radio,
                "Payment: selected Checking Account",
                form_ready_fn=self._ach_form_ready,
                form_was_confirmed=True,
                timeout=20 if auto_flow else 15,
            ):
                pass
            else:
                self.log("Checking Account radio issue: could not select Checking Account")
                if self._plaid_warning_modal_visible():
                    return build_payment_failure_result(
                        "modal", "plaid_manual_confirm", payment_diag()
                    )
                return build_payment_failure_result("radio", "payment_ach_radio", payment_diag())
        _pause(0.6 if auto_flow else 0.4)
        if not self._wait_for_ach_form_ready(timeout=15):
            self.log("Payment: ACH fields not enabled after Checking radio")

        transit = row_ach_transit_digits(row)
        account = row_ach_account_digits(row)
        bank = ach_bank_name_from_row(row)

        def wait_enabled(el_id, timeout=15):
            end = time.time() + timeout
            while time.time() < end:
                el = d.find_element(By.ID, el_id)
                if not el.get_attribute("disabled"):
                    return el
                _pause(0.2)
            return d.find_element(By.ID, el_id)

        fills = (
            ("automatic_payment_method_form_bank_transfer_routing_number", transit, "ach_transit", "Transit #"),
            (
                "automatic_payment_method_form_bank_transfer_routing_number_confirmation",
                transit,
                "ach_transit",
                "Transit # confirm",
            ),
            ("automatic_payment_method_form_bank_transfer_account_number", account, "ach_account", "Account #"),
            (
                "automatic_payment_method_form_bank_transfer_account_number_confirmation",
                account,
                "ach_account",
                "Account # confirm",
            ),
            ("automatic_payment_method_form_bank_transfer_name", bank, "ach_bank", "Bank"),
        )
        for el_id, value, failure_key, label in fills:
            try:
                el = wait_enabled(el_id, timeout=15)
                set_input_exact(el, value, d)
                _pause(0.2)
            except Exception as e:
                self.log(f"{label} issue: {e}")
                return build_payment_failure_result("fields", failure_key, payment_diag())

        # 8.16.16 (Owner 10/20): every ACH row, savings included, goes to PrivateCompany2 selected as Checking.
        # If PrivateCompany2 rejects the account, that rejection is recorded like any other (payment_not_verified)
        # and the run moves on - no pre-skip, no card fallback, no retry with another account type.
        says_savings = ach_account_type_from_row(row) == ACH_ACCOUNT_TYPE_SAVINGS
        savings_note = ACH_SAVINGS_AS_CHECKING_NOTE if says_savings else ""
        if says_savings:
            self.log("Payment: account says ACH Savings - entering it on PrivateCompany2 as Checking")
        try:
            type_el = wait_enabled("automatic_payment_method_form_bank_transfer_account_type", timeout=8)
            select_ach_account_type_option(type_el, ACH_ACCOUNT_TYPE_CHECKING, select_cls=Select)
            d.execute_script(
                "var e=new Event('change',{bubbles:true}); arguments[0].dispatchEvent(e);",
                type_el,
            )
        except Exception as e:
            self.log(f"ACH account type left at default Checking: {e}")

        _pause(0.4)
        if not self._click_same_as_mailing_address():
            return build_payment_failure_result("fields", "ach_mailing", payment_diag())
        if not self._select_payment_frequency_monthly():
            self.log("Payment: Monthly frequency not selected — continuing")

        try:
            finalize = self.wait_clickable(By.ID, "finalize-button", timeout=25 if auto_flow else 20)
            robust_click(d, finalize)
            # HOME PARITY (2026-09-03): Home used to skip this settle pause
            # entirely (0.0s), so it sampled the page ~0.8s sooner than Auto and
            # could read 'finalize button gone' before the submit had actually
            # gone through. Both modes now get the same pause.
            _pause(0.8)
        except Exception as e:
            self.log(f"Finalize click issue: {e}")
            return build_payment_failure_result("finalize", "finalize_click", payment_diag())

        self._maybe_skip_phone_verification()
        _pause(1.0)
        if self._wait_payment_submission_verified():
            return PaymentResult(
                ok=True,
                note="ach added" + (f"; {savings_note}" if savings_note else ""),
                payment_stage="verified",
            )
        rejected = build_payment_failure_result("verified", "payment_not_verified", payment_diag())
        if savings_note:
            self.log(f"Payment: PrivateCompany2 did not accept the ACH Savings account entered as Checking - recorded, moving on")
            rejected.note = f"{rejected.note}; {savings_note}" if rejected.note else savings_note
        return rejected

    def manual_payment_card_and_finalize(self, row) -> PaymentResult:
        """Fill ACH, card, or Provide Later, then click Finalize."""
        d = self.driver
        raw_card = str(row.get("Card Number", "") or "").strip()
        has_card = bool(only_digits(raw_card))
        auto_flow = self.mode == "auto"
        payment_live_retry = bool(getattr(self, "_payment_live_retry", False))
        method = resolve_conversion_payment_method(row)

        def payment_diag() -> list[str]:
            return self._collect_privatecompany2_diagnostics("payment")[:2]

        page_wait = 50 if payment_live_retry else 40
        if not self._wait_for_payment_page_ready(timeout=page_wait):
            self.log("Payment: page controls not ready before opening form")
        form_confirmed, modal_failure = self._open_payment_form_if_needed(
            want_ach=(method == PAYMENT_METHOD_ACH)
        )
        if modal_failure:
            self.log(f"Payment: Plaid WARNING modal blocked form ({modal_failure})")
            return build_payment_failure_result("modal", modal_failure, payment_diag())

        if method == PAYMENT_METHOD_ACH:
            return self._fill_ach_fields_and_finalize(row, payment_diag, form_confirmed)

        credit_radio_selectors = (
            (By.XPATH, "//label[@for='payment_method_credit1']"),
            (By.CSS_SELECTOR, "label[for='payment_method_credit1']"),
            (By.ID, "payment_method_credit1"),
        )

        if method == PAYMENT_METHOD_PROVIDE_LATER or not has_card:
            try:
                if auto_flow:
                    try:
                        provide_label = self.wait_clickable(By.ID, "provider-later-label", timeout=10)
                        robust_click(d, provide_label)
                        _pause(0.4)
                    except Exception:
                        provide = self.wait_clickable(By.ID, "payment_method_check1", timeout=10)
                        robust_click(d, provide)
                        _pause(0.3)
                else:
                    provide = self.wait_clickable(By.ID, "payment_method_check1", timeout=15)
                    robust_click(d, provide)
                finalize = self.wait_clickable(By.ID, "finalize-button", timeout=25 if auto_flow else 15)
                robust_click(d, finalize)
                self.log("No Card Number in CSV — selecting 'Provide Later' and submitting.")
                if auto_flow:
                    self._maybe_skip_phone_verification()
                _pause(1.0)
                if self._wait_payment_submission_verified():
                    return PaymentResult(
                        ok=True,
                        note="Provide Later — no card in CSV",
                        payment_stage="provide_later",
                    )
                return build_payment_failure_result(
                    "provide_later",
                    "provide_later_failed",
                    payment_diag(),
                )
            except Exception as e:
                self.log(f"Provide Later selection issue: {e}")
                return build_payment_failure_result(
                    "provide_later",
                    "provide_later_failed",
                    payment_diag(),
                )

        radio_timeout = 25 if payment_live_retry else (20 if auto_flow else 15)
        radio_retry_wait = 12.0 if payment_live_retry else 8.0
        modal_block = self._fail_if_plaid_modal_blocking(payment_diag)
        if modal_block is not None:
            return modal_block
        if not self._click_payment_radio_with_retry(
            credit_radio_selectors,
            "Payment: selected Credit Card",
            form_ready_fn=self._card_form_ready,
            form_was_confirmed=form_confirmed,
            timeout=radio_timeout,
            retry_wait=radio_retry_wait,
        ):
            diag = payment_diag()
            recovered, rec_note = self._recover_payment_blockers(row, diag)
            if rec_note:
                self.log(rec_note)
            if not (
                recovered
                and self._click_payment_radio_with_retry(
                    credit_radio_selectors,
                    "Payment: selected Credit Card",
                    form_ready_fn=self._card_form_ready,
                    form_was_confirmed=True,
                    timeout=20 if auto_flow else 15,
                )
            ):
                self.log("Payment Card radio issue: could not select Credit Card")
                if self._plaid_warning_modal_visible():
                    return build_payment_failure_result(
                        "modal", "plaid_manual_confirm", payment_diag()
                    )
                return build_payment_failure_result("radio", "payment_card_radio", payment_diag())
        _pause(0.6 if auto_flow else 0.4)

        def wait_enabled(by, locator, timeout=15):
            end = time.time() + timeout
            while time.time() < end:
                el = d.find_element(by, locator)
                if not el.get_attribute("disabled"):
                    return el
                _pause(0.2)
            return d.find_element(by, locator)

        def select_by_value_with_change(select_el, value):
            sel = Select(select_el)
            val = str(value)
            try:
                sel.select_by_value(val)
            except Exception:
                pass
            try:
                d.execute_script(
                    "var e=new Event('change',{bubbles:true}); arguments[0].dispatchEvent(e);", select_el
                )
            except Exception:
                pass

        try:
            if auto_flow:
                name_el = wait_enabled(By.ID, "automatic_payment_method_form_payment_card_name", timeout=15)
                name_el.clear()
                name_el.send_keys(str(row.get("Name On Card", "")).strip())
            else:
                name_el = self.wait_present(By.ID, "automatic_payment_method_form_payment_card_name", timeout=15)
                set_input_exact(name_el, str(row.get("Name On Card", "")).strip(), d)
            _pause(0.2)
        except Exception as e:
            self.log(f"Name on card problem: {e}")
            return build_payment_failure_result("fields", "name_on_card", payment_diag())

        try:
            if auto_flow:
                num_el = wait_enabled(By.ID, "automatic_payment_method_form_payment_card_number", timeout=15)
                num_el.clear()
                num_el.send_keys(only_digits(raw_card))
            else:
                num_el = d.find_element(By.ID, "automatic_payment_method_form_payment_card_number")
                set_input_exact(num_el, only_digits(raw_card), d)
            _pause(0.2)
        except Exception as e:
            self.log(f"Card Number issue: {e}")
            return build_payment_failure_result("fields", "card_number", payment_diag())

        try:
            if auto_flow:
                m_el = wait_enabled(By.ID, "automatic_payment_method_form_payment_card_expiration_2i", timeout=15)
                select_by_value_with_change(m_el, int(only_digits(row.get("Expiration Month", "1")) or 1))
            else:
                m_el = Select(d.find_element(By.ID, "automatic_payment_method_form_payment_card_expiration_2i"))
                m_el.select_by_value(str(int(only_digits(row.get("Expiration Month", "1")) or 1)))
            _pause(0.2)
        except Exception as e:
            self.log(f"Exp Month issue: {e}")
            return build_payment_failure_result("fields", "exp_month", payment_diag())

        try:
            if auto_flow:
                y_el = wait_enabled(By.ID, "automatic_payment_method_form_payment_card_expiration_1i", timeout=15)
                select_by_value_with_change(y_el, int(only_digits(row.get("Year", "2028")) or 2028))
            else:
                y_el = Select(d.find_element(By.ID, "automatic_payment_method_form_payment_card_expiration_1i"))
                y_el.select_by_value(str(int(only_digits(row.get("Year", "2028")) or 2028)))
            _pause(0.2)
        except Exception as e:
            self.log(f"Exp Year issue: {e}")
            return build_payment_failure_result("fields", "exp_year", payment_diag())

        cvv_value = payment_cvv_from_row(row)
        if cvv_value is not None:
            try:
                if auto_flow:
                    cvv_el = wait_enabled(By.ID, "automatic_payment_method_form_payment_card_cvv", timeout=15)
                    set_input_exact(cvv_el, cvv_value, d)
                else:
                    cvv_el = d.find_element(By.ID, "automatic_payment_method_form_payment_card_cvv")
                    set_input_exact(cvv_el, cvv_value, d)
                _pause(0.2)
            except Exception as e:
                self.log(f"CVV issue: {e}")
                return build_payment_failure_result("fields", "cvv", payment_diag())
        else:
            self.log("CVV omitted — blank/zero in CSV (QoL-N19)")

        try:
            finalize = self.wait_clickable(By.ID, "finalize-button", timeout=25 if auto_flow else 20)
            robust_click(d, finalize)
            # HOME PARITY (2026-09-03): Home used to skip this settle pause
            # entirely (0.0s), so it sampled the page ~0.8s sooner than Auto and
            # could read 'finalize button gone' before the submit had actually
            # gone through. Both modes now get the same pause.
            _pause(0.8)
        except Exception as e:
            self.log(f"Finalize click issue: {e}")
            return build_payment_failure_result("finalize", "finalize_click", payment_diag())

        if auto_flow:
            self._maybe_skip_phone_verification()

        _pause(1.0)
        if self._wait_payment_submission_verified():
            return PaymentResult(ok=True, note="card added", payment_stage="verified")
        return build_payment_failure_result("verified", "payment_not_verified", payment_diag())

    def _snapshot_loan_id_watermark(self) -> None:
        """Record the newest loan already on the list before this quote is paid."""
        try:
            slug = getattr(self, "dealer_slug", "") or resolve_dealer_slug()
            self._loan_id_watermark = snapshot_newest_loan_account(
                self.driver, slug, log=self.log
            )
        except Exception as exc:
            self.log(f"Loan ID watermark snapshot issue: {exc}")

    def _capture_loan_id_from_loans_list(
        self, row: dict, *, thank_you_reached: bool = False
    ) -> tuple[str, str]:
        """Capture Loan ID after payment verify (thank-you URL first, then search-first list)."""
        try:
            row_mode = resolve_row_mode(row)
        except ValueError:
            row_mode = self.mode
        return capture_loan_id(
            self.driver,
            row,
            row_mode,
            self.log,
            thank_you_reached=thank_you_reached,
            claimed_ids=getattr(self, "loan_id_claims", None),
            dealer_slug=getattr(self, "dealer_slug", "") or resolve_dealer_slug(),
            loan_id_watermark=getattr(self, "_loan_id_watermark", "") or "",
        )

    def _precheck_already_converted(self, row: dict) -> dict | None:
        """8.16.18: SKIPPED result when this quote already has an active PrivateCompany2 loan, else None.
        Any error here is logged and the quote is attempted as before."""
        enabled = getattr(self, "precheck_already_converted", None)
        if enabled is None:
            enabled = precheck_already_converted_enabled()
            self.precheck_already_converted = enabled
        if not enabled:
            return None
        try:
            try:
                row_mode = resolve_row_mode(row)
            except ValueError:
                row_mode = self.mode
            slug = getattr(self, "dealer_slug", "") or resolve_dealer_slug()
            loan_id, status, how = find_active_loan_for_quote(
                self.driver, row, row_mode, dealer_slug=slug, log=self.log
            )
        except Exception as exc:
            self.log(f"Pre-check issue (quote will be attempted): {exc}")
            return None
        if not loan_id:
            return None
        message = format_already_converted_message(loan_id, status)
        qid = cell_or_blank(row_get_ci(row, "Quote ID", "QuoteId", "quote_id"))
        self.log(f"Pre-check: quote {qid} {message} - skipping, not re-tried")
        return {
            "status": "SKIPPED",
            "error_type": ALREADY_CONVERTED_ERROR_TYPE,
            "error_message": message,
            "email_used": "",
            "loan_id": loan_id,
            "notes": f"Pre-check: {how}; quote not attempted",
            "payment_stage": "",
            "primary_failure": "",
        }

    def _plan_unavailable_existing_loan(self, row: dict, failure, row_notes: list) -> dict | None:
        """8.16.18: PrivateCompany2 said plan unavailable. Before logging that, look for an active loan on this
        VIN. This quote's own loan (passes the pre-check rules) -> SKIPPED already converted. An
        older loan on the vehicle -> keep the plan-unavailable FAIL but lead with that loan."""
        try:
            slug = getattr(self, "dealer_slug", "") or resolve_dealer_slug()
            already = self._precheck_already_converted(row)
            if already:
                already["notes"] = (already.get("notes") or "") + "; found after PrivateCompany2 plan unavailable"
                return already
            acct, status, created = find_active_loan_on_vin(self.driver, row, dealer_slug=slug, log=self.log)
        except Exception as exc:
            self.log(f"Plan-unavailable loan lookup issue: {exc}")
            return None
        if acct:
            original = failure.error_message
            when = f", created {created:%m/%d/%Y}" if created else ""
            failure.error_message = (
                f"already has active PrivateCompany2 loan {acct} ({status}{when}) on this VIN - "
                "not this quote's loan (older contract or another customer); PrivateCompany2 plan unavailable"
            )
            row_notes.append(f"PrivateCompany2 said: {original}")
        return None

    # --- process_row ------------------------------------------------------

    def process_row(self, row, max_retries=2) -> dict:
        """Run one conversion. Returns status dict."""
        self.abort_current.clear()
        email_used = ""
        email_fallback: dict | None = None
        row_notes: list[str] = []
        reached_payment = False
        data_fix_attempted = False
        pre_norm_notes = apply_pre_attempt_row_normalization(row)
        autofix_notes: list[str] = []
        live_retry_enabled = getattr(self, "live_autofix_retry", True)
        self._city_live_retry = False
        self._payment_live_retry = False
        already = self._precheck_already_converted(row)
        if already:
            return already
        for attempt in range(max_retries + 1):
            row_notes.clear()
            if pre_norm_notes and not data_fix_attempted:
                row_notes.extend(pre_norm_notes)
            if autofix_notes:
                row_notes.extend(autofix_notes)
            reached_payment = False
            email_fallback = None
            self._contact_refresh_used = False
            self._reset_region_city_state()
            self._guard_row = row  # PROPOSAL (popup guard)
            self._dup_modal_accepted = False
            self._pending_dup_failure = None
            try:
                self.wait_if_paused()
                self.check_abort()
                pay_method = resolve_conversion_payment_method(row)
                if pay_method == PAYMENT_METHOD_ACH:
                    ach_err = validate_ach_csv(row)
                    if ach_err:
                        raise ConversionFailure(INVALID_ACH_ERROR_TYPE, ach_err)
                else:
                    card_err = validate_card_number_csv(row.get("Card Number", ""))
                    if card_err:
                        raise ConversionFailure("invalid_card_number", card_err)
                cap_err = validate_monthly_payment_cap(row)
                if cap_err:
                    raise ConversionFailure(MONTHLY_PAYMENT_EXCEEDS_LIMIT_ERROR_TYPE, cap_err)
                self._snapshot_loan_id_watermark()
                self.start_new_quote()
                self.check_abort()

                if self.mode == "auto":
                    self.fill_customer_vehicle(row)
                    ready, step_et, step_em = self.advance_step1_auto()
                    if not ready:
                        self._fail_conversion(step_et, step_em)
                    if self._region_city_retry_note:
                        row_notes.append(self._region_city_retry_note)
                    prot_note = self.choose_protection_term_cost_auto(row)
                    if prot_note:
                        row_notes.append(prot_note)
                    self.set_payment_day_and_validate_term(row)
                else:
                    self.fill_customer_and_property(row)
                    ready, step_et, step_em = self.go_to_select_protections()
                    if not ready:
                        self._fail_conversion(step_et, step_em)
                    if self._region_city_retry_note:
                        row_notes.append(self._region_city_retry_note)
                    self.choose_protection_coverage_term_home(row)
                    self.select_payment_date_and_submit_home(row)

                self.check_abort()
                email_used, email_fallback, policy_note = self.fill_contact_and_next(row)
                if email_fallback:
                    row_notes.append(
                        format_email_fallback_note(
                            email_fallback["csv_email"],
                            email_fallback["used_email"],
                        )
                    )
                if policy_note:
                    row_notes.append(policy_note)
                if self.mode != "auto":
                    self._wait_and_handle_cell_phone_authorization(timeout=10)
                    prot = self._advance_protection_information_home_if_present(
                        row, log_prefix="before payment: "
                    )
                    if prot:
                        row_notes.append(prot)
                    # HOME PARITY FIX (2026-09-03): Auto already fails the row when
                    # Protection Information cannot be cleared (see the
                    # mode == "auto" guard in set_payment_day_and_validate_term).
                    # Home only logged and fell through to payment, so the quote
                    # stayed in quote status, no loan was ever created, and the row
                    # still reported SUCCESS. Only engages when the step is *still*
                    # on screen, so rows that already work are unaffected.
                    if self._has_protection_information():
                        cleared, pi_note = self._ensure_protection_information_cleared(
                            row, log_prefix="before payment: "
                        )
                        if pi_note:
                            row_notes.append(pi_note)
                        if not cleared and self._has_protection_information():
                            producer_hint = cell_or_blank(
                                row_get_ci(row, "Policy Number", "policy_number")
                            )
                            field_missing = any(
                                "Producer Code Number not filled" in str(n)
                                for n in row_notes
                            )
                            if not producer_hint or field_missing:
                                retry_label = (
                                    "missing producer field: "
                                    if field_missing and producer_hint
                                    else "blank policy: "
                                )
                                self.click_protection_options_next(log_prefix=retry_label)
                                _pause(1.0)
                                cleared, pi_retry = self._ensure_protection_information_cleared(
                                    row, log_prefix=retry_label
                                )
                                if pi_retry:
                                    row_notes.append(pi_retry)
                            if not cleared and self._has_protection_information():
                                self._fail_protections_incomplete(
                                    row,
                                    "Still on Protection Information before payment"
                                    + (
                                        f" (Policy Number {producer_hint})"
                                        if producer_hint
                                        else " (Policy Number blank)"
                                    ),
                                )
                payment_result = self.manual_payment_card_and_finalize(row)
                reached_payment = True
                if payment_result.note:
                    row_notes.append(payment_result.note)
                pay_method = resolve_conversion_payment_method(row)
                if not payment_result.ok and pay_method in (
                    PAYMENT_METHOD_ACH,
                    PAYMENT_METHOD_CARD,
                ):
                    self._fail_conversion(
                        payment_result.error_type or "card_not_added",
                        payment_result.error_message or payment_result.note,
                        payment_stage=payment_result.payment_stage,
                        primary_failure=payment_result.primary_failure,
                    )

                # THANK-YOU CHECKPOINT: wait for Thank You or /loans/{id} as proof
                # of finalize, then prefer scraping that URL/Account # when present
                # (2026-09-28 search-first training target). Loans-list search is
                # the fallback when Thank You has no usable loan ID.
                thank_you_reached = wait_for_thank_you_or_loan_url(
                    self.driver, log=self.log
                )
                if not thank_you_reached:
                    row_notes.append("thank_you_not_reached")

                loan_id, capture_note = self._capture_loan_id_from_loans_list(
                    {**row, "email_used": email_used} if email_used else row,
                    thank_you_reached=thank_you_reached,
                )
                if capture_note:
                    row_notes.append(capture_note)
                payment_succeeded = bool(reached_payment and payment_result.ok)
                loan_id_capture_failed = payment_succeeded and not str(loan_id or "").strip()
                # NO-SUCCESS-WITHOUT-A-LOAN (2026-09-03): status used to be
                # hardcoded SUCCESS and was never downgraded, so a row that
                # finalized nothing still counted as a win. INCOMPLETE (not FAIL)
                # is deliberate: payment may already have been added, so these
                # need review rather than a blind re-run.
                row_incomplete = (
                    loan_id_capture_failed
                    or not str(loan_id or "").strip()
                    or not thank_you_reached
                )
                notes_out = "; ".join(row_notes) if row_notes else ""
                success_result: dict = {
                    "status": "INCOMPLETE" if row_incomplete else "SUCCESS",
                    "error_type": "",
                    "error_message": "",
                    "email_used": email_used,
                    "loan_id": loan_id,
                    "notes": notes_out,
                    "payment_stage": payment_result.payment_stage if payment_result.ok else "",
                    "primary_failure": "",
                }
                if loan_id_capture_failed:
                    success_result["loan_id"] = LOAN_ID_ERROR_TOKEN
                    success_result["error_type"] = LOAN_ID_CAPTURE_ERROR_TYPE
                    success_result["error_message"] = format_loan_id_capture_error_message(
                        capture_note or "Loan ID not captured after successful finalize"
                    )
                if email_fallback:
                    success_result["error_type"] = EMAIL_FALLBACK_ERROR_TYPE
                    success_result["error_message"] = format_email_fallback_error_message(
                        email_fallback["csv_email"],
                        email_fallback["used_email"],
                    )
                if row_incomplete:
                    err_for_shot = success_result.get("error_type") or "incomplete"
                    notes_out = self._append_failure_screenshot_note(notes_out, row, err_for_shot)
                    success_result["notes"] = notes_out
                return success_result
            except ConversionFailure as e:
                self._append_card_not_attempted(row_notes, reached_payment)
                if e.error_type == PRIVATECOMPANY2_PLAN_UNAVAILABLE_ERROR_TYPE and not reached_payment:
                    already = self._plan_unavailable_existing_loan(row, e, row_notes)
                    if already:
                        return already
                notes_out = "; ".join(row_notes) if row_notes else ""
                self.log(f"Row failed: [{e.error_type}] {e.error_message}")
                if is_live_autofix_eligible(
                    e.error_type,
                    e.error_message,
                    row,
                    reached_payment=reached_payment,
                    data_fix_attempted=data_fix_attempted,
                    live_retry_enabled=live_retry_enabled,
                    email_used=email_used,
                ):
                    corrections = apply_privatecompany1_row_corrections(
                        row,
                        e.error_type,
                        e.error_message,
                        email_used=email_used,
                    )
                    protection_retry = (
                        e.error_type == "protections_incomplete" and not corrections
                    )
                    city_retry = e.error_type in CITY_ERROR_TYPES and not corrections
                    payment_radio_retry = (
                        e.error_type == "payment_radio_failed"
                        and not corrections
                        and not _payment_error_email_fixable(
                            e.error_type, e.error_message
                        )
                    )
                    payment_modal_retry = (
                        e.error_type == "payment_modal_failed" and not corrections
                    )
                    payment_stage_retry = payment_radio_retry or payment_modal_retry
                    if (
                        corrections
                        or protection_retry
                        or city_retry
                        or payment_stage_retry
                    ):
                        data_fix_attempted = True
                        if corrections:
                            autofix_notes = [
                                f"QoL-N23: auto-fix retry — {'; '.join(corrections)}"
                            ]
                            self.log(
                                "QoL-N23: live auto-fix retry after "
                                f"[{e.error_type}]: {'; '.join(corrections)}"
                            )
                        elif city_retry:
                            self._city_live_retry = True
                            autofix_notes = [
                                "QoL-N23: live retry — Step 1 city/region re-select"
                            ]
                            self.log(
                                "QoL-N23: live retry after "
                                f"[{e.error_type}]: {e.error_message}"
                            )
                        elif payment_stage_retry:
                            self._payment_live_retry = True
                            autofix_notes = [
                                "QoL-N25: live retry — payment radio re-select"
                                if payment_radio_retry
                                else "QoL-N25: live retry — Plaid manual payment modal"
                            ]
                            self.log(
                                "QoL-N25: live retry after "
                                f"[{e.error_type}]: {e.error_message}"
                            )
                        else:
                            autofix_notes = [
                                "QoL-N25: live retry — Protection Information clear"
                            ]
                            self.log(
                                "QoL-N25: live retry after "
                                f"[{e.error_type}]: {e.error_message}"
                            )
                        continue
                notes_out = self._append_failure_screenshot_note(notes_out, row, e.error_type)
                return {
                    "status": "FAIL",
                    "error_type": e.error_type,
                    "error_message": e.error_message,
                    "email_used": email_used,
                    "loan_id": "",
                    "notes": notes_out,
                    "payment_stage": getattr(e, "payment_stage", ""),
                    "primary_failure": getattr(e, "primary_failure", ""),
                }
            except Exception as e:
                error_str = str(e).lower()
                self._append_card_not_attempted(row_notes, reached_payment)
                notes_out = "; ".join(row_notes) if row_notes else ""
                if self.abort_current.is_set() or "credit inquiry" in error_str:
                    return {
                        "status": "SKIPPED",
                        "error_type": "credit_inquiry_outdated",
                        "error_message": str(e),
                        "email_used": email_used,
                        "loan_id": "",
                        "notes": notes_out or "SKIPPED: credit inquiry outdated",
                    }
                if "vin already exists" in error_str:
                    self.log(
                        "✗ VIN already exists → failing this Auto row and continuing to the next CSV line."
                    )
                    return {
                        "status": "FAIL",
                        "error_type": "VIN already exists",
                        "error_message": str(e),
                        "email_used": email_used,
                        "loan_id": "",
                        "notes": notes_out or "VIN already exists — remaining Auto steps skipped; next CSV row continues",
                    }
                if stale_element_should_retry(reached_payment, attempt) and isinstance(
                    e, StaleElementReferenceException
                ):
                    self.log(
                        "FS-B37: stale element before payment — retrying this quote once"
                    )
                    continue
                chromeish = is_chromeish_browser_error(error_str)
                _stopping = getattr(self, "stop_event", None) is not None and self.stop_event.is_set()
                if chromeish and attempt < max_retries and not _stopping:
                    self.log(f"Retry attempt {attempt + 1}/{max_retries} after Chrome crash recovery...")
                    try:
                        self.restart_browser_and_login()
                        _pause(2.0)
                        continue
                    except Exception as restart_err:
                        self.log(f"Browser restart failed: {restart_err}")
                self.log(f"Row failed: {e}")
                traceback.print_exc()
                if isinstance(e, TimeoutException):
                    err_type, err_msg = self._format_timeout_failure(e, row)
                else:
                    err_type = type(e).__name__
                    err_msg = _strip_chromedriver_stacktrace(str(e)) or str(e)
                    if (
                        isinstance(e, StaleElementReferenceException)
                        and reached_payment
                    ):
                        err_msg = (
                            f"{err_msg} Check PrivateCompany2 for a loan before re-running this quote."
                        )
                    if err_type == "RuntimeError" or len(err_msg) > 500:
                        et2, short = classify_privatecompany2_page_dump(err_msg)
                        if et2 != "RuntimeError" or len(short) < len(err_msg):
                            err_type, err_msg = et2, short
                notes_out = self._append_failure_screenshot_note(notes_out, row, err_type)
                return {
                    "status": "FAIL",
                    "error_type": err_type,
                    "error_message": err_msg,
                    "email_used": email_used,
                    "loan_id": "",
                    "notes": notes_out,
                }
        self._append_card_not_attempted(row_notes, reached_payment)
        notes_out = "; ".join(row_notes) if row_notes else ""
        return {
            "status": "FAIL",
            "error_type": "max_retries",
            "error_message": "Max retries reached",
            "email_used": email_used,
            "loan_id": "",
            "notes": notes_out,
        }


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class App:
    def __init__(self, root):
        self.root = root
        mem = get_memory_stats()
        self._recommended_workers = recommended_max_workers(mem)
        self.csv_path = tk.StringVar()
        self.headless = tk.BooleanVar(value=True)
        self.low_resource = tk.BooleanVar(value=True)
        self.worker_mode = tk.StringVar(value="ram_efficiency")
        self.workers = tk.IntVar(value=max(1, min(self._recommended_workers, 2)))
        self.max_step_delay = tk.DoubleVar(value=PAUSE_CEILING_DEFAULT)
        self.mode_var = tk.StringVar(value="(auto-detect from CSV)")
        self.counter_var = tk.StringVar(value="Ready — no file selected")
        self.eta_var = tk.StringVar(value="")
        self.paused = threading.Event()
        self._bot = None
        self._bots = []
        self._log_lock = threading.Lock()
        self._ui_lock = threading.Lock()
        self._ram_poll_id = None
        self._running = False

        build_modern_ui(self)
        self._start_system_poll()
        self._refresh_telemetry()


    def toggle_pause(self) -> None:
        if self.paused.is_set():
            self.paused.clear()
            self.logger("▶ Resumed")
        else:
            self.paused.set()
            self.logger("⏸ Paused")

    def logger(self, msg: str) -> None:
        """Thread-safe log append (workers call this from background threads)."""

        def _append() -> None:
            with self._log_lock:
                self.log_text.insert("end", msg + "\n")
                msg_lower = msg.lower()
                start, end = "end-2c", "end-1c"
                if "✓" in msg or "success" in msg_lower or "finished" in msg_lower:
                    self.log_text.tag_add("success", start, end)
                elif "✗" in msg or "fail" in msg_lower or "error" in msg_lower or "crash" in msg_lower:
                    self.log_text.tag_add("error", start, end)
                elif "⚠" in msg or "warning" in msg_lower or "note" in msg_lower:
                    self.log_text.tag_add("warning", start, end)
                elif "processing" in msg_lower or "launching" in msg_lower or "waiting" in msg_lower:
                    self.log_text.tag_add("info", start, end)
                self.log_text.see("end")

        try:
            self.root.after(0, _append)
        except Exception:
            try:
                _append()
            except Exception:
                pass

    def _set_progress(self, done: int, total: int) -> None:
        def _upd() -> None:
            with self._ui_lock:
                self.progress["value"] = done
                self.counter_var.set(f"{done}/{total} processed")

        try:
            self.root.after(0, _upd)
        except Exception:
            pass


    def _show_template_menu(self) -> None:
        btn = getattr(self, "_template_btn", None)
        if btn is None:
            return
        try:
            x = btn.winfo_rootx()
            y = btn.winfo_rooty() + btn.winfo_height()
            self._template_menu.post(x, y)
        except tk.TclError:
            pass

    def _apply_csv_path(self, p: str) -> None:
        self.csv_path.set(p)
        try:
            df = pd.read_csv(p, nrows=0)
            mode = detect_mode(df.columns)
            self.mode_var.set("MIXED (Policy Type)" if mode == "mixed" else mode.upper())
        except Exception as e:
            self.mode_var.set(f"(detect failed: {e})")

    def use_sample_template(self, kind: str) -> None:
        p = resolve_sample_template(kind)
        if not p:
            samples = ensure_samples_dir() or find_samples_dir() or "(Samples folder not found)"
            messagebox.showerror(
                "Template missing",
                f"Could not find {SAMPLE_TEMPLATES.get(kind, kind)}.\n\nLooked in:\n{samples}",
            )
            return
        self._apply_csv_path(p)
        try:
            os.startfile(p)
        except OSError:
            pass

    def pick_csv(self) -> None:
        p = filedialog.askopenfilename(title="Select CSV", filetypes=[("CSV Files", "*.csv")])
        if p:
            self._apply_csv_path(p)

    def _set_eta(self, line: str) -> None:
        def _upd() -> None:
            self.eta_var.set(line)
        try:
            self.root.after(0, _upd)
        except Exception:
            pass

    def _set_ram_strip(self, line: str) -> None:
        def _upd() -> None:
            self.ram_var.set(line)
        try:
            self.root.after(0, _upd)
        except Exception:
            pass

    def _refresh_telemetry(self, active_workers: int | None = None) -> None:
        if active_workers is not None:
            self._active_workers = int(active_workers)
        mem = get_memory_stats()
        cpu = get_cpu_percent()
        max_w = int(self.workers.get() or 1)
        if mem.get("ok"):
            self.stat_ram.set(f"{mem.get('system_percent', 0)}%")
            used = mem.get("system_used_gb", 0)
            total = mem.get("system_total_gb", 0)
            self.stat_ram.set(f"{mem.get('system_percent', 0)}%  ({used}/{total} GB)")
            self.stat_cpu.set(f"{cpu:.0f}%")
            chrome_mb = mem.get("chrome_mb", 0)
            chrome_n = mem.get("chrome_count", 0)
            self.stat_chrome.set(f"{chrome_mb:.0f} MB  ({chrome_n} proc)")
        else:
            self.stat_ram.set("—")
            self.stat_cpu.set("—")
            self.stat_chrome.set("—")
        if self._running and self._active_workers:
            self.stat_workers.set(f"{self._active_workers} active / {max_w} max")
        else:
            self.stat_workers.set(f"idle · queue up to {max_w}")
        self._set_ram_strip(
            format_system_dashboard(
                mem,
                cpu,
                active_workers=self._active_workers,
                max_workers=max_w,
                running=self._running,
            )
        )

    def _poll_ram_strip_idle(self, active_workers: int = 0) -> None:
        self._refresh_telemetry(active_workers)

    def _start_system_poll(self) -> None:
        self._stop_system_poll()

        def _tick() -> None:
            self._refresh_telemetry()
            self._system_poll_id = self.root.after(1000, _tick)

        self._system_poll_id = self.root.after(1000, _tick)

    def _stop_system_poll(self) -> None:
        if self._system_poll_id is not None:
            try:
                self.root.after_cancel(self._system_poll_id)
            except Exception:
                pass
            self._system_poll_id = None

    def _start_ram_poll(self) -> None:
        """Legacy alias — telemetry always runs; flag running state during jobs."""
        self._running = True

    def _stop_ram_poll(self) -> None:
        self._running = False
        self._active_workers = 0
        self._refresh_telemetry()

    def run_clicked(self) -> None:
        path = self.csv_path.get().strip()
        if not path:
            messagebox.showerror("Missing CSV", "Please choose a CSV file.")
            return
        try:
            df, _enc = read_conversion_input_csv(path)
        except Exception as e:
            messagebox.showerror("CSV Error", f"Could not read CSV:\n{e}")
            return

        for col in df.columns:
            if str(col).strip().lower() == "customer zip code":
                df[col] = df[col].astype(str)

        try:
            mode = detect_mode(df.columns)
        except ValueError as e:
            messagebox.showerror("Header mismatch", str(e))
            return
        self.mode_var.set("MIXED (Policy Type)" if mode == "mixed" else mode.upper())

        df = normalize_input_columns(df)
        missing = validate_headers(df, mode)
        if missing:
            messagebox.showerror("Header mismatch", "Missing columns:\n" + "\n".join(missing))
            return

        if mode == "mixed":
            row_issues = validate_mixed_rows(df)
            if row_issues:
                preview = "\n".join(row_issues[:8])
                extra = f"\n… and {len(row_issues) - 8} more" if len(row_issues) > 8 else ""
                messagebox.showwarning(
                    "CSV preflight",
                    f"{len(row_issues)} row(s) will skip at run (Fixes workbook after).\n\n"
                    f"{preview}{extra}\n\nGood rows will still convert.",
                )
        elif mode == "home" and "Apt/Suite/Unit" in {str(c).strip() for c in df.columns}:
            if "Apt/Suit/Unit" not in {str(c).strip() for c in df.columns}:
                df = df.rename(columns={"Apt/Suite/Unit": "Apt/Suit/Unit"})

        cfg_path = find_config_path()
        if not cfg_path:
            messagebox.showerror(
                "Missing config.txt",
                "Create a config.txt with:\n\n[CREDENTIALS]\nemail=you@example.com\npassword=yourpassword",
            )
            return
        cfg = ConfigParser()
        cfg.read(cfg_path)
        try:
            email = cfg.get("CREDENTIALS", "email")
            password = cfg.get("CREDENTIALS", "password")
        except Exception:
            messagebox.showerror("Config Error", "config.txt must contain [CREDENTIALS] email=… and password=…")
            return

        try:
            workers = int(self.workers.get())
        except Exception:
            workers = 1
        rec = self._recommended_workers
        workers = max(1, min(rec, workers))
        worker_mode = str(self.worker_mode.get() or "ram_efficiency").strip().lower()
        if worker_mode == "manual" and workers > rec:
            self.logger(f"⚠ Manual workers {workers} exceeds recommended max {rec} — may stress RAM.")

        try:
            os.environ["BOT_PAUSE_SECONDS"] = str(float(self.max_step_delay.get()))
        except Exception:
            os.environ["BOT_PAUSE_SECONDS"] = str(PAUSE_CEILING_DEFAULT)

        low_resource = bool(self.low_resource.get()) or worker_mode == "ram_efficiency"
        headless = bool(self.headless.get())

        self.btn_run.config(state="disabled")
        self.progress["value"] = 0
        self.progress["maximum"] = max(len(df), 1)
        self.counter_var.set(f"Starting: 0/{len(df)} processed")
        self.eta_var.set("")
        self._start_ram_poll()

        def _run() -> None:
            try:
                run_conversion(
                    df,
                    email,
                    password,
                    headless,
                    mode,
                    path,
                    worker_mode=worker_mode,
                    max_workers=workers,
                    low_resource=low_resource,
                    app_ref=self,
                    log=self.logger,
                    on_progress=lambda done, total: self._set_progress(done, total),
                    on_eta=self._set_eta,
                    on_ram_strip=self._set_ram_strip,
                    on_worker_count=lambda n: self._poll_ram_strip_idle(n),
                    bots_register=lambda bots: setattr(self, "_bots", list(bots)),
                    bots_clear=lambda: (setattr(self, "_bots", []), setattr(self, "_bot", None)),
                )
            finally:
                self._stop_ram_poll()
                try:
                    self.root.after(0, lambda: self.btn_run.config(state="normal"))
                except Exception:
                    self.btn_run.config(state="normal")

        threading.Thread(target=_run, daemon=True).start()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
