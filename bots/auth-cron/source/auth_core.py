"""
Updated Auth Cron In Progress Bot — PrivateCompany1 CRM payment authorization core.

Modern remake of Auth Cron (test1.exe), with recovered payment flow:
  CSV (Quote ID, Policy No, Amount) → Add Payment dialog →
  Payment Type + Method Source (Credit Card | Paper Check) → results CSV.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from configparser import ConfigParser
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

_BOTS_SHARED = Path(__file__).resolve().parents[2] / "_shared"
if str(_BOTS_SHARED) not in sys.path:
    sys.path.insert(0, str(_BOTS_SHARED))
from privatecompany1_option_text import option_text as _privatecompany1_option_text  # noqa: E402
import privatecompany1_method_load as _iml  # noqa: E402  (2026-12-04: click a saved method until it has really loaded)

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from command_center.hub_bot_paths import app_base_dir, default_config_path


BASE_DIR = app_base_dir(__file__)
LOGIN_URL = "https://<tenant>.crm.privatecompany1.example.com/secure/masterframe.aspx"
HOME_URL = "https://<tenant>.crm.privatecompany1.example.com/secure/homepage.aspx"
POLICY_URL = (
    "https://<tenant>.crm.privatecompany1.example.com/secure/sales/policy.aspx?policyid={quote_id}"
)
DEFAULT_INPUT_CSV = BASE_DIR / "auth_cron_input.csv"
DEFAULT_CONFIG = default_config_path(__file__)
DEFAULT_RESULTS = BASE_DIR / "auth_cron_results.csv"

ELEMENT_WAIT_SECONDS = 30
AJAX_SETTLE_SECONDS = 3
POST_ACTION_PAUSE_SECONDS = 2

PAYMENT_TYPE_OPTIONS = (
    "",
    "Down Payment",
    "Finance Payment",
    "Cancel Refund",
    "Down Payment Refund",
    "Finance Payment Refund",
    "Miscellaneous Charge",
    "Adjustment Refund",
)
METHOD_SOURCE_OPTIONS = ("Credit Card", "Paper Check")
DEFAULT_PAYMENT_TYPE = "Finance Payment"
DEFAULT_METHOD_SOURCE = "Credit Card"

# FS-B25: block auths over this amount (all payment types).
# Private value (a cap limited price); production reads the real number from private config. 0 in this public copy fails closed: 
# every amount counts as over the ceiling, so no row is authorized.
AUTH_AMOUNT_CEILING = 0.0

LOADER_XPATH = '//div[@id="RadAjaxLoadingPanel1rapAddEditPayment1"]'
PAYMENT_ROWS_XPATH = (
    '//div[@class="rgDataDiv" and contains(@id,"DetailsFormView_rgPayment")]//tbody//tr'
)
PAYMENTS_TAB_XPATH = "//ul//li//a/span/span[contains(.,'Payments')]/../.."

STATUS_LABELS = {
    "processed": "Processed",
    "declined": "Declined",
    "skipped": "Skipped",
    "duplicate": "Duplicate",
    "auth_error": "Auth Error",
    "error": "Error",
    "pending": "Pending",
    # 2026-11-09 (A1): PrivateCompany1 shows the new payment as "Not Processed" (or blank) after
    # re-checks - NOT counted as Processed and never used for a PrivateCompany2 mail-in.
    "not_confirmed": "Not Confirmed",
}

NOT_CONFIRMED_PREFIX = "Not Confirmed"
NOT_PROCESSED_RECHECKS = 3
NOT_PROCESSED_RECHECK_SECONDS = 3.0

HEADER_ALIASES = {
    "quote id": "quote_id",
    "quoteid": "quote_id",
    "quote_id": "quote_id",
    "policy id": "quote_id",
    "policyid": "quote_id",
    "policy no": "policy_no",
    "policy no.": "policy_no",
    "policy number": "policy_no",
    "policyno": "policy_no",
    "policy_no": "policy_no",
    "contract number": "policy_no",
    "amount": "amount",
    "payment amount": "amount",
    "auth amount": "amount",
}

CSV_TEMPLATE_HEADERS = ("Quote ID", "Policy No", "Amount")
CSV_TEMPLATE_SAMPLE_ROW = ("<QUOTE_ID>", "<POLICY_NO>", "<AMOUNT>")

POLICY_TABS_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rtsPolicyTabs"
PAYMENTS_GRID_DATA_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rgPayments_GridData"
FINANCE_PAYMENT_METHOD_ID = (
    "ctl00_ContentPlaceHolder1_DetailsFormView_ddlFinancePaymentMethod"
)
MONTHLY_INVOICE_PAYMENT_VALUE = "Monthly Invoice"

PAYMENTS_COL_DATE = 5
PAYMENTS_COL_TYPE = 6
PAYMENTS_COL_AMOUNT = 7
PAYMENTS_COL_STATUS = 8
PAYMENTS_COL_METHOD = 9
PAYMENTS_COL_LAST4 = 10
RECENT_PAYMENT_DAYS = 7

_EXCEL_SERIAL_EPOCH = datetime(1899, 12, 30)
_EXCEL_SERIAL_MIN = 20000
_EXCEL_SERIAL_MAX = 80000
_DATE_PARSE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y/%m/%d", "%m/%d/%y")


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


class StopRequested(Exception):
    """Raised when a worker is asked to stop."""


class _UserStopOnly:
    """Stop object for AFTER the Authorize click (2026-12-05): set only by an explicit user Stop.

    The run wind-down sets the shared stop_event too (progress stall / completion); on 12/05 that cut four
    result reads short and dropped the rows. Same rule as PrivateCompany2 Collection Cron's no-answer re-check.
    user_stopped: callable -> bool, or None (then nothing stops the read; it ends by itself after 10 checks).
    """

    def __init__(self, user_stopped=None) -> None:
        self._user_stopped = user_stopped

    def is_set(self) -> bool:
        if self._user_stopped is None:
            return False
        try:
            return bool(self._user_stopped())
        except Exception:  # noqa: BLE001 - unreadable flag = not a user Stop
            return False

    def wait(self, seconds: float) -> bool:
        end = time.monotonic() + max(0.0, float(seconds))
        while True:
            if self.is_set():
                return True
            left = end - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(0.25, left))


AUTHORIZE_RESULT_UNREAD = (
    "Not Confirmed: Stop was pressed after Authorize was clicked - the result was not read. "
    "Check this payment in PrivateCompany1 before running the row again"
)


class BrowserSessionLost(Exception):
    """Chrome session died. Never auto-opens a new browser."""


class MethodSourceUnavailable(Exception):
    """Selected method source is not in the Method Source dropdown."""

    def __init__(self, requested: str, available: list[str] | None = None) -> None:
        self.requested = requested
        self.available = [opt for opt in (available or []) if (opt or "").strip()]
        super().__init__(requested)


class MethodTypeUnavailable(Exception):
    """No Credit Card token could be chosen in ddlMethodType."""

    def __init__(self, available: list[str] | None = None) -> None:
        self.available = [opt for opt in (available or []) if (opt or "").strip()]
        super().__init__("Credit Card method type unavailable")


FINANCING_NON_TOKEN_VALUES = frozenset(
    {"", "-1", "Monthly Invoice", "Paper Check", "Bank Transfer"}
)


METHOD_SOURCE_PLACEHOLDERS = frozenset({"", "select", "select one", "choose one", "--"})
DUPLICATE_DIALOG_PHRASES = (
    "duplicate transaction",
    "duplicate payment",
    "already been processed",
    "transaction has already",
    "payment has already",
)


# ---------------------------------------------------------------------------
# Config / CSV helpers
# ---------------------------------------------------------------------------


def resolve_config_path(config_path: Path | None = None) -> Path:
    path = config_path or DEFAULT_CONFIG
    if path.exists():
        return path
    alt = BASE_DIR / "Config.txt"
    if alt.exists():
        return alt
    raise FileNotFoundError(f"Config file not found. Expected {DEFAULT_CONFIG} or {alt}")


def load_config(config_path: Path | None = None) -> tuple[str, str]:
    path = resolve_config_path(config_path)
    text = path.read_text(encoding="utf-8")
    parser = ConfigParser()
    try:
        parser.read_string(text)
        if parser.has_section("login"):
            username = parser.get("login", "username", fallback="").strip()
            password = parser.get("login", "password", fallback="").strip()
            if username and password:
                return username, password
    except Exception:
        pass
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip().lower()] = value.strip()
    username = values.get("username", "")
    password = values.get("password", "")
    if not username or not password:
        raise ValueError("config must include [login] username and password")
    return username, password


def normalize_header(name: str) -> str:
    key = re.sub(r"\s+", " ", (name or "").strip()).lower()
    return HEADER_ALIASES.get(key, key.replace(" ", "_"))


def normalize_id_value(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if re.fullmatch(r"\d+(\.0+)?", raw):
        return raw.split(".", 1)[0]
    if re.search(r"[eE]", raw) or ("." in raw and raw.replace(".", "", 1).isdigit()):
        try:
            return str(int(Decimal(raw)))
        except (InvalidOperation, ValueError, OverflowError):
            pass
    digits = re.sub(r"[^\d]", "", raw)
    return digits or raw


def normalize_amount(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"[^\d.]", "", raw)
    if not digits:
        return raw
    try:
        return f"{float(digits):.2f}"
    except ValueError:
        return raw


def amounts_equal(left: str, right: str) -> bool:
    try:
        return abs(float(normalize_amount(left)) - float(normalize_amount(right))) < 0.005
    except ValueError:
        return normalize_amount(left) == normalize_amount(right)


def _parse_amount_float(amount: str) -> float | None:
    try:
        return float(normalize_amount(amount))
    except ValueError:
        return None


def amount_exceeds_auth_ceiling(amount: str) -> bool:
    """FS-B25: True when normalized amount is strictly greater than AUTH_AMOUNT_CEILING."""
    value = _parse_amount_float(amount)
    if value is None:
        return False
    return value > AUTH_AMOUNT_CEILING


def format_amount_ceiling_skip(amount: str) -> str:
    display = normalize_amount(amount) or (amount or "").strip()
    cap = f"{AUTH_AMOUNT_CEILING:.0f}"
    return (
        f"Skipped: amount ${display} exceeds ${cap} authorization safety limit — check CSV"
    )


def find_over_ceiling_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    offenders: list[dict[str, str]] = []
    for row in rows:
        amt = str(row.get("amount", "")).strip()
        if amount_exceeds_auth_ceiling(amt):
            offenders.append(row)
    return offenders


def format_amount_ceiling_validate_error(offenders: list[dict[str, str]]) -> str:
    n = len(offenders)
    if n == 0:
        return ""
    samples: list[str] = []
    for row in offenders[:5]:
        qid = str(row.get("quote_id", "")).strip() or "?"
        amt = normalize_amount(str(row.get("amount", ""))) or "?"
        samples.append(f"Quote {qid} ${amt}")
    cap = f"{AUTH_AMOUNT_CEILING:.0f}"
    tail = ", ".join(samples)
    if n > len(samples):
        tail += f", … (+{n - len(samples)} more)"
    return (
        f"FS-B25: {n} row(s) exceed ${cap} authorization safety limit ({tail}). "
        "Fix the CSV before running."
    )


def _sanitize_date_raw(raw: str) -> str:
    value = (raw or "").strip()
    if not value:
        return ""
    for ch in ("\u2011", "\u2212", "\u2013", "\u2014"):
        value = value.replace(ch, "-")
    if " " in value:
        value = value.split(" ", 1)[0].strip()
    if "T" in value and value[:4].isdigit():
        value = value.split("T", 1)[0].strip()
    return value


def _datetime_from_excel_serial(serial: int) -> datetime:
    return datetime.fromordinal(_EXCEL_SERIAL_EPOCH.toordinal() + serial)


def parse_payment_date(raw: str) -> datetime:
    value = _sanitize_date_raw(raw)
    if not value:
        raise ValueError("Payment date is required")
    if re.fullmatch(r"\d+(\.0+)?", value):
        try:
            serial = int(float(value))
            if _EXCEL_SERIAL_MIN <= serial <= _EXCEL_SERIAL_MAX:
                return _datetime_from_excel_serial(serial)
        except (ValueError, OverflowError):
            pass
    for fmt in _DATE_PARSE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized payment date: {raw}")


def normalize_payment_date(raw: str) -> str:
    return parse_payment_date(raw).strftime("%m/%d/%Y")


def payment_dates_match(grid_date: str, check_date: str) -> bool:
    left = (grid_date or "").strip()
    right = normalize_payment_date(check_date)
    if not left:
        return False
    try:
        return normalize_payment_date(left) == right
    except ValueError:
        return left == right


def today_payment_date() -> str:
    return datetime.now().strftime("%m/%d/%Y")


def normalize_last4(value: str) -> str:
    digits = re.sub(r"[^\d]", "", value or "")
    return digits[-4:] if len(digits) >= 4 else digits


def parse_method_label(text: str) -> tuple[str, str]:
    """Return (brand_hint, last4) from labels like ``Visa ....8475``."""
    raw = (text or "").strip()
    last4 = normalize_last4(raw)
    brand = raw.split("....", 1)[0].strip() if "...." in raw else raw
    return brand, last4


def is_cc_method_type_option(option: dict[str, str]) -> bool:
    """True when ddlMethodType row is a stored card token (not check/ACH/bank)."""
    value = (option.get("value") or "").strip()
    text = (option.get("text") or "").strip()
    low = text.lower()
    if value in FINANCING_NON_TOKEN_VALUES or text in FINANCING_NON_TOKEN_VALUES:
        return False
    if low in ("paper check", "bank transfer", "select", "select one"):
        return False
    if "ach" in low and "...." not in text:
        return False
    if value.isdigit():
        return True
    if "...." in text:
        return True
    for brand in ("visa", "master", "amex", "american express", "discover"):
        if brand in low:
            return True
    return False


def _expire_sort_key(expire: str) -> tuple[int, int]:
    """Sort key from scrape-style ``month/year`` expire string."""
    month_part, _, year_part = (expire or "").partition("/")
    month_d = re.sub(r"\D", "", month_part)
    year_d = re.sub(r"\D", "", year_part)
    if not month_d or not year_d:
        return (0, 0)
    try:
        m = int(month_d)
        y = int(year_d)
    except ValueError:
        return (0, 0)
    if y < 100:
        y += 2000
    if not 1 <= m <= 12:
        return (0, 0)
    return (y, m)


def card_is_expired_for_auth(month_text: str, year_text: str) -> bool:
    """Expired when (year, month) is strictly before current month."""
    y, m = _expire_sort_key(f"{month_text}/{year_text}")
    if y <= 0 or m <= 0:
        return False
    now = datetime.now()
    return (y, m) < (now.year, now.month)


def _token_for_last4(
    cc_options: list[dict[str, str]], last4: str
) -> str | None:
    if not last4:
        return None
    matches = [
        o
        for o in cc_options
        if normalize_last4(o.get("text") or "") == last4
    ]
    if not matches:
        return None
    return (matches[-1].get("value") or "").strip() or None


def pick_method_type_token(
    financing_snapshot: dict | None,
    method_type_options: list[dict[str, str]],
    cards_on_file: list[dict[str, str]] | None = None,
) -> str | None:
    """Choose ddlMethodType: newest unexpired CC from scan (FS-B35), else financing (FS-B34)."""
    cc_options = [o for o in method_type_options if is_cc_method_type_option(o)]
    if not cc_options:
        return None

    valid_cc = [
        c
        for c in (cards_on_file or [])
        if (c.get("kind") or "CC") == "CC" and c.get("expired") == "No"
    ]
    if valid_cc:
        best = max(valid_cc, key=lambda c: _expire_sort_key(c.get("expire") or ""))
        token = _token_for_last4(cc_options, normalize_last4(best.get("last4") or ""))
        if token:
            return token

    snap = financing_snapshot or {}
    fin_val = str(snap.get("value") or "").strip()
    fin_text = str(snap.get("text") or "").strip()
    _, fin_last4 = parse_method_label(fin_text)

    if fin_val.isdigit():
        for opt in cc_options:
            if (opt.get("value") or "").strip() == fin_val:
                return fin_val

    if fin_last4:
        token = _token_for_last4(cc_options, fin_last4)
        if token:
            return token

    if fin_val in FINANCING_NON_TOKEN_VALUES or not fin_val.isdigit():
        if len(cc_options) == 1:
            return (cc_options[0].get("value") or "").strip() or None
        return None

    return None


def _open_add_edit_methods_dialog(driver: webdriver.Chrome) -> None:
    """2026-12-04 (Owner: safety first): open Add/Edit Methods with PrivateCompany1's own OpenPaymentMethodDialog('contactid=N'),
    like other bots and the Contract Card Vault. Never select "--Add/Edit Methods--" (-1) in the Payment Source
    dropdown: PrivateCompany1 then jumps it to its FIRST option and SAVES it (proven 10/21 on <QUOTE_ID>). No fallback to the flip."""
    driver.switch_to.default_content()
    ddl = WebDriverWait(driver, 20).until(
        EC.presence_of_element_located((By.ID, FINANCE_PAYMENT_METHOD_ID))
    )
    match = re.search(r"'(contactid=\d+)'", ddl.get_attribute("onchange") or "")
    if not match:
        raise RuntimeError("contact id not found on the Payment Source dropdown - Add/Edit Methods not opened")
    opened = driver.execute_script(
        "if (typeof OpenPaymentMethodDialog !== 'function') { return false; }"
        "OpenPaymentMethodDialog(arguments[0]); return true;",
        match.group(1),
    )
    if not opened:
        raise RuntimeError("PrivateCompany1's OpenPaymentMethodDialog is missing - Add/Edit Methods not opened")
    WebDriverWait(driver, 25).until(
        EC.presence_of_element_located((By.NAME, "AddEditPaymentMethodDialog"))
    )
    frame = driver.find_element(By.NAME, "AddEditPaymentMethodDialog")
    driver.switch_to.frame(frame)
    WebDriverWait(driver, 20).until(
        EC.presence_of_element_located(
            (By.CSS_SELECTOR, "ul.rlbList li.rlbItem, #ddlSourceType")
        )
    )


def _close_add_edit_methods_dialog(driver: webdriver.Chrome) -> None:
    driver.switch_to.default_content()
    try:
        btn = WebDriverWait(driver, 3).until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    "#RadWindowWrapper_ctl00_ContentPlaceHolder1_AddEditPaymentMethodDialog .rwCloseButton",
                )
            )
        )
        driver.execute_script("arguments[0].click();", btn)
    except Exception:
        pass
    dynamic_pause(driver, "after close methods dialog", kind="ui")


def _read_field_in_methods_frame(driver: webdriver.Chrome, element_id: str) -> str:
    try:
        el = driver.find_element(By.ID, element_id)
        return (el.get_attribute("value") or "").strip()
    except Exception:
        return ""


def _select_text_in_methods_frame(driver: webdriver.Chrome, element_id: str) -> str:
    try:
        el = driver.find_element(By.ID, element_id)
        return _privatecompany1_option_text(Select(el).first_selected_option)
    except Exception:
        return ""


def _methods_form_signature(driver: webdriver.Chrome) -> dict[str, str]:
    return driver.execute_script(
        """
        function sel(id) {
          const el = document.getElementById(id);
          if (!el || !el.options || el.selectedIndex < 0) return '';
          const o = el.options[el.selectedIndex];
          return (o.text || o.textContent || '').trim();
        }
        function val(id) {
          const el = document.getElementById(id);
          return el ? (el.value || '').trim() : '';
        }
        return {
          source: sel('ddlSourceType'),
          card: val('txtCreditCardNum'),
          ach: val('txtACHTransitNum'),
          month: sel('ddlExpireMonth'),
          year: sel('ddlExpireYear')
        };
        """
    ) or {}


def _read_one_method_row(
    driver: webdriver.Chrome, index: int, sig: dict[str, str]
) -> dict[str, str] | None:
    source = sig.get("source") or _select_text_in_methods_frame(driver, "ddlSourceType")
    if not source:
        return None
    if "ACH" in source.upper():
        return {
            "index": str(index),
            "kind": "ACH",
            "source": source,
            "last4": normalize_last4(_read_field_in_methods_frame(driver, "txtACHAccountNum")),
            "expire": "",
            "expired": "",
        }
    month = sig.get("month") or _select_text_in_methods_frame(driver, "ddlExpireMonth")
    year = sig.get("year") or _select_text_in_methods_frame(driver, "ddlExpireYear")
    expired = "Yes" if card_is_expired_for_auth(month, year) else "No"
    return {
        "index": str(index),
        "kind": "CC",
        "source": source,
        "last4": normalize_last4(_read_field_in_methods_frame(driver, "txtCreditCardNum")),
        "expire": f"{month}/{year}".strip("/"),
        "expired": expired,
    }


def _card_from_list_label(text: str, index: int) -> dict[str, str] | None:
    low = (text or "").lower()
    kind = "ACH" if "ach" in low or "checking" in low else "CC"
    month_match = re.search(
        r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d{1,2})\s*[/\-]\s*(20\d{2})",
        low,
    )
    # 2026-12-04 (Grok review): PrivateCompany1's new chips read "Visa ....2031" - a bare 20xx is the LAST 4, not an expiry.
    # Only a real month/year in the label counts; anything else is clicked and read from the form.
    if not month_match:
        return None
    month = month_match.group(1)
    year = month_match.group(2)
    last4 = normalize_last4(text)
    if kind == "ACH":
        return {
            "index": str(index),
            "kind": "ACH",
            "source": text,
            "last4": last4,
            "expire": "",
            "expired": "",
        }
    expired = "Yes" if card_is_expired_for_auth(month, year) else "No"
    return {
        "index": str(index),
        "kind": "CC",
        "source": text,
        "last4": last4,
        "expire": f"{month}/{year}".strip("/"),
        "expired": expired,
    }


def _read_payment_method_cards(driver: webdriver.Chrome) -> list[dict[str, str]]:
    labels = driver.execute_script(
        """
        return [...document.querySelectorAll('ul.rlbList li.rlbItem')].map(
          li => ((li.innerText || li.textContent || '').replace(/\\s+/g, ' ').trim())
        );
        """
    )
    labels = [str(x) for x in (labels or [])]
    if not labels:
        row = _read_one_method_row(driver, 1, _methods_form_signature(driver))
        return [row] if row else []

    cards: list[dict[str, str]] = []
    needs_click: list[int] = []
    for idx, label in enumerate(labels):
        parsed = _card_from_list_label(label, idx + 1)
        if parsed:
            cards.append(parsed)
        else:
            needs_click.append(idx)
            cards.append({})

    if not needs_click:
        return cards

    for idx in needs_click:
        # 2026-12-04 (Owner): PrivateCompany1's new screen opens on an empty "New payment method" form and a click on a saved
        # method sometimes does not load it (and it can be half-filled for a moment). Wait for "Editing <method>",
        # re-click up to 3 clicks; a method that never loads is skipped (not read from a stale/empty form).
        items = driver.find_elements(By.CSS_SELECTOR, "ul.rlbList li.rlbItem")
        if idx >= len(items):
            continue
        item = items[idx]
        rlb = item.find_elements(By.CSS_SELECTOR, ".rlbText")
        target = rlb[0] if rlb else item
        label = _iml.item_label(item)
        if not _iml.click_until_loaded(
            driver, target, label,
            refind=lambda t=label: _iml.find_item_by_label(driver, t),
            log=lambda m: logging.getLogger(__name__).info("On-file CC scan: %s", m),
        ):
            # 2026-12-04 (Grok review): never pick a card from a partial scan (an older card could win). An incomplete
            # scan returns nothing, so the method type comes from the Payment Source exactly as before the scan existed.
            logging.getLogger(__name__).warning(
                "On-file CC scan incomplete: '%s' did not load - using the Payment Source instead", label)
            return []
        row = _read_one_method_row(driver, idx + 1, _methods_form_signature(driver))
        if row:
            cards[idx] = row
    return [row for row in cards if row]


def collect_cc_methods_readonly(
    driver: webdriver.Chrome,
    stop_event=None,
) -> list[dict[str, str]]:
    """Open Add/Edit Methods, list CC rows (last4 + expiry), close dialog. Read-only."""
    if stop_event is not None and stop_event.is_set():
        raise StopRequested("Stop requested")
    _open_add_edit_methods_dialog(driver)
    cards = _read_payment_method_cards(driver)
    _close_add_edit_methods_dialog(driver)
    return [c for c in cards if c.get("kind") == "CC"]


def read_method_type_options(driver: webdriver.Chrome) -> list[dict[str, str]]:
    raw = driver.execute_script(
        """
        const ddl = document.querySelector('select[name="ddlMethodType"]');
        if (!ddl) return [];
        return [...ddl.options].map((o) => ({
          value: (o.value || '').trim(),
          text: (o.text || '').trim(),
        }));
        """
    )
    if not isinstance(raw, list):
        return []
    return [
        {"value": str(row.get("value") or ""), "text": str(row.get("text") or "")}
        for row in raw
        if isinstance(row, dict)
    ]


def wait_for_cc_method_type_options(
    driver: webdriver.Chrome,
    *,
    timeout: float = 18.0,
    poll: float = 0.25,
) -> list[dict[str, str]]:
    """Poll ddlMethodType until at least one CC token appears or timeout."""
    deadline = time.time() + timeout
    last: list[dict[str, str]] = []
    while time.time() < deadline:
        last = read_method_type_options(driver)
        if any(is_cc_method_type_option(o) for o in last):
            return last
        time.sleep(poll)
    return last


def _find_column(normalized: dict[str, str], candidates: tuple[str, ...]) -> str | None:
    for name in candidates:
        if name in normalized:
            return normalized[name]
    return None


def read_authorizations(csv_path: Path) -> list[dict[str, str]]:
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Input CSV not found: {csv_path}")

    rows: list[dict[str, str]] = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV has no header row")
        normalized = {normalize_header(h): h for h in reader.fieldnames if h}
        quote_col = _find_column(normalized, ("quote_id",))
        policy_col = _find_column(normalized, ("policy_no",))
        amount_col = _find_column(normalized, ("amount",))
        if not quote_col or not amount_col:
            raise ValueError(
                "CSV must include Quote ID and Amount columns "
                f"(found: {', '.join(reader.fieldnames)})"
            )

        for index, raw in enumerate(reader, start=2):
            quote_id = normalize_id_value(raw.get(quote_col, ""))
            policy_no = (raw.get(policy_col, "") if policy_col else "").strip()
            amount = normalize_amount(raw.get(amount_col, ""))
            if not quote_id and not amount:
                continue
            if not quote_id:
                raise ValueError(f"Row {index}: Quote ID is required")
            if not amount:
                raise ValueError(f"Row {index}: Amount is required")
            rows.append(
                {
                    "quote_id": quote_id,
                    "policy_no": policy_no,
                    "amount": amount,
                }
            )
    if not rows:
        raise ValueError("CSV contains no usable authorization rows")
    return rows


def generate_template_csv(output_path: Path) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_TEMPLATE_HEADERS)
        writer.writerow(CSV_TEMPLATE_SAMPLE_ROW)
    return output_path


def split_into_chunks(items: list, worker_count: int) -> list[list]:
    count = max(1, min(worker_count, len(items) if items else 1))
    if not items:
        return [[] for _ in range(count)]
    chunk_size, remainder = divmod(len(items), count)
    chunks: list[list] = []
    start = 0
    for index in range(count):
        size = chunk_size + (1 if index < remainder else 0)
        chunks.append(items[start : start + size])
        start += size
    return chunks


def write_results(results: list[dict[str, str]], output_path: Path) -> None:
    fieldnames = [
        "worker_id",
        "quote_id",
        "policy_no",
        "amount",
        "payment_type",
        "method_source",
        "available_methods",
        "status",
        "reason_code",
        "reason_detail",
        "message",
        "timestamp",
    ]
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)


def summarize_results(results: list[dict[str, str]]) -> dict:
    counts = {key: 0 for key in STATUS_LABELS if key != "pending"}
    by_reason: dict[str, int] = {}
    for row in results:
        status = row.get("status", "error")
        if status not in counts:
            status = "error"
        counts[status] = counts.get(status, 0) + 1
        code = (row.get("reason_code") or "").strip()
        if not code:
            _, code, _ = parse_auth_reason(row.get("message", ""))
        if code:
            by_reason[code] = by_reason.get(code, 0) + 1
    return {"total": len(results), **counts, "by_reason_code": by_reason}


# ---------------------------------------------------------------------------
# Browser / wait helpers
# ---------------------------------------------------------------------------


def _hidden_chrome_service(executable_path: str | None = None) -> Service:
    """ChromeDriver without a black console window on Windows."""
    kwargs: dict = {"log_output": os.devnull}
    if executable_path:
        kwargs["executable_path"] = executable_path
    service = Service(**kwargs)
    if sys.platform == "win32":
        service.creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return service


def create_driver(headless: bool = False, worker_id: int = 1) -> webdriver.Chrome:
    options = ChromeOptions()
    options.add_argument("--disable-notifications")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-logging"])
    options.page_load_strategy = "eager"
    if headless:
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--window-size=1920,1080")
    else:
        offset = (worker_id - 1) * 40
        options.add_argument(f"--window-position={80 + offset},{60 + offset}")
        options.add_argument("--window-size=1280,900")

    try:
        driver = bind_safe_quit(webdriver.Chrome(service=_hidden_chrome_service(), options=options))
    except WebDriverException:
        wdm_root = Path.home() / ".wdm" / "drivers" / "chromedriver" / "win64"
        candidates = sorted(
            wdm_root.rglob("chromedriver.exe"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise
        driver = bind_safe_quit(webdriver.Chrome(
            service=_hidden_chrome_service(str(candidates[0])), options=options
        ))

    driver.implicitly_wait(0)
    driver.set_page_load_timeout(60)
    return driver


def wait_for(driver: webdriver.Chrome, seconds: int = ELEMENT_WAIT_SECONDS) -> WebDriverWait:
    return WebDriverWait(driver, seconds)


def wait_present(driver: webdriver.Chrome, locator, timeout: int = 20):
    return WebDriverWait(driver, timeout).until(EC.presence_of_element_located(locator))


def wait_clickable(driver: webdriver.Chrome, locator, timeout: int = 20):
    return WebDriverWait(driver, timeout).until(EC.element_to_be_clickable(locator))


def step_delay(seconds: float, stop_event=None) -> None:
    """Legacy fixed pause — prefer dynamic_pause when a driver is available."""
    env_max = float(os.getenv("BOT_PAUSE_SECONDS", "0") or "0")
    delay = float(seconds or 0)
    if env_max > 0:
        delay = env_max if delay <= 0 else min(delay, env_max)
    if delay <= 0:
        return
    _interruptible_sleep(delay, stop_event)


def _interruptible_sleep(seconds: float, stop_event=None) -> None:
    if seconds <= 0:
        return
    if stop_event is None:
        time.sleep(seconds)
        return
    if stop_event.wait(seconds):
        raise StopRequested("Stop requested")


def short_pause(seconds: float = 0.5) -> None:
    time.sleep(seconds)


def js_click(driver: webdriver.Chrome, el) -> None:
    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
    short_pause(0.15)
    driver.execute_script("arguments[0].click();", el)


def is_driver_alive(driver: webdriver.Chrome | None) -> bool:
    if driver is None:
        return False
    try:
        _ = driver.current_url
        return True
    except Exception:
        return False


def dismiss_alerts(driver: webdriver.Chrome, timeout: float = 0.5) -> str | None:
    try:
        WebDriverWait(driver, timeout).until(EC.alert_is_present())
        alert = driver.switch_to.alert
        text = (alert.text or "").strip()
        alert.accept()
        return text
    except TimeoutException:
        return None
    except Exception:
        return None


def login(
    driver: webdriver.Chrome,
    username: str,
    password: str,
    delay_seconds: float = 0,
    stop_event=None,
) -> None:
    driver.get(LOGIN_URL)
    dynamic_pause(driver, "login page load", kind="page", stop_event=stop_event)
    wait = wait_for(driver)
    wait.until(EC.presence_of_element_located((By.NAME, "txtUsername")))
    user_input = driver.find_element(By.NAME, "txtUsername")
    password_input = driver.find_element(By.NAME, "txtPassword")
    user_input.clear()
    user_input.send_keys(username)
    dynamic_pause(driver, kind="ui", stop_event=stop_event)
    password_input.clear()
    password_input.send_keys(password)
    dynamic_pause(driver, kind="ui", stop_event=stop_event)
    wait.until(EC.element_to_be_clickable((By.NAME, "btnLogin"))).click()
    # Original Auth Cron did not hard-wait on homepage; allow either landing.
    try:
        wait.until(lambda d: "masterframe" not in (d.current_url or "").lower() or "homepage" in (d.current_url or "").lower())
    except TimeoutException:
        pass
    dynamic_pause(driver, "after login", kind="page", stop_event=stop_event)


def _ensure_main_window(driver: webdriver.Chrome) -> None:
    try:
        handles = driver.window_handles
    except WebDriverException as exc:
        raise BrowserSessionLost("Browser window closed") from exc
    if not handles:
        raise BrowserSessionLost("No browser windows left")
    try:
        driver.current_window_handle
    except WebDriverException:
        driver.switch_to.window(handles[-1])


def _ajax_idle(driver: webdriver.Chrome) -> bool:
    try:
        return bool(
            driver.execute_script(
                "return (typeof Sys === 'undefined' || !Sys.WebForms || "
                "!Sys.WebForms.PageRequestManager.getInstance().get_isInAsyncPostBack());"
            )
        )
    except Exception:
        return True


def _page_is_settled(driver: webdriver.Chrome) -> bool:
    """True when document is complete, jQuery idle (if present), and ASP.NET not postbacking."""
    try:
        ready = driver.execute_script("return document.readyState === 'complete';")
        if not ready:
            return False
        busy = driver.execute_script(
            "return typeof jQuery !== 'undefined' && jQuery.active > 0;"
        )
        if busy:
            return False
        return _ajax_idle(driver)
    except Exception:
        return True


def _pause_ceiling(kind: str) -> float:
    max_s = float(os.getenv("BOT_PAUSE_SECONDS", "0") or "0")
    if max_s > 0:
        return max_s
    if kind == "postback":
        return float(os.getenv("BOT_POSTBACK_SETTLE_SECONDS", "8") or "8")
    if kind == "page":
        return 15.0
    return 0.0


def dynamic_pause(
    driver: webdriver.Chrome,
    label: str = "",
    kind: str | None = None,
    stop_event=None,
) -> None:
    """
    QoL-04 dynamic step delay: short floor, poll until CRM ready, drawer value is ceiling.
    Selenium wait.until elsewhere still enforces real readiness.
    """
    floor = float(os.getenv("BOT_PAUSE_FLOOR", "0.12") or "0.12")
    kind = kind or "ui"
    if floor > 0:
        _interruptible_sleep(floor, stop_event)

    if kind == "ui":
        return

    ceiling = _pause_ceiling(kind)
    started = time.monotonic()
    deadline = started + max(ceiling, 0.5)
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            raise StopRequested("Stop requested")
        if _page_is_settled(driver):
            _interruptible_sleep(0.08, stop_event)
            if _page_is_settled(driver):
                return
        _interruptible_sleep(0.1, stop_event)


def _wait_ajax_settle(
    driver: webdriver.Chrome,
    seconds: float = AJAX_SETTLE_SECONDS,
    stop_event=None,
) -> None:
    """QoL-04 postback settle — delegates to dynamic_pause."""
    _ = seconds
    dynamic_pause(driver, kind="postback", stop_event=stop_event)


def _wait_policy_ready(driver: webdriver.Chrome, seconds: int = 40) -> None:
    _ensure_main_window(driver)
    driver.switch_to.default_content()
    wait_for(driver, seconds).until(
        EC.presence_of_element_located(
            (By.ID, "ctl00_ContentPlaceHolder1_DetailsFormView_hdnPolicyId")
        )
    )


def open_policy(driver: webdriver.Chrome, quote_id: str, delay_seconds: float = 0, stop_event=None) -> None:
    driver.switch_to.default_content()
    driver.get(POLICY_URL.format(quote_id=quote_id))
    dynamic_pause(driver, "after policy load", kind="page", stop_event=stop_event)
    _wait_policy_ready(driver)


def open_policy_tab(
    driver: webdriver.Chrome,
    tab_text: str,
    ready_css: str | None = None,
    timeout: int = 30,
) -> bool:
    driver.switch_to.default_content()
    _ensure_main_window(driver)
    result = driver.execute_script(
        """
        const stripId = arguments[0];
        const wanted = (arguments[1] || '').trim().toLowerCase();
        function norm(s) {
          return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim().toLowerCase();
        }
        try {
          if (typeof $find === 'function') {
            const strip = $find(stripId);
            if (strip && strip.get_tabs) {
              const tabs = strip.get_tabs();
              for (let i = 0; i < tabs.get_count(); i++) {
                const tab = tabs.getTab(i);
                if (norm(tab.get_text()) !== wanted) continue;
                if (tab.get_selected && tab.get_selected()) {
                  return { ok: true, already: true, method: 'telerik' };
                }
                if (tab.click) { tab.click(); return { ok: true, method: 'telerik-click' }; }
                if (tab.set_selected) {
                  tab.set_selected(true);
                  return { ok: true, method: 'telerik-select' };
                }
              }
            }
          }
        } catch (e) {}
        const strip = document.getElementById(stripId) || document;
        const links = [...strip.querySelectorAll('a.rtsLink')];
        for (const link of links) {
          const label = link.querySelector('.rtsTxt');
          if (!label || norm(label.innerText || label.textContent) !== wanted) continue;
          if ((link.className || '').includes('rtsSelected')) {
            return { ok: true, already: true, method: 'dom' };
          }
          link.scrollIntoView({ block: 'nearest' });
          link.click();
          return { ok: true, method: 'dom-click' };
        }
        return {
          ok: false,
          error: 'tab-not-found',
          tabs: links.map(l => {
            const t = l.querySelector('.rtsTxt');
            return norm(t ? (t.innerText || t.textContent) : '');
          }),
        };
        """,
        POLICY_TABS_ID,
        tab_text,
    ) or {"ok": False, "error": "tab script failed"}
    if not result.get("ok"):
        raise TimeoutException(
            f"Could not open {tab_text} tab: TimeoutException: Message: "
            f"{result.get('error')} (tabs={result.get('tabs')})"
        )
    if not result.get("already"):
        _wait_ajax_settle(driver)
        _ensure_main_window(driver)
    if ready_css:
        try:
            wait_present(driver, (By.CSS_SELECTOR, ready_css), timeout=timeout)
        except TimeoutException as exc:
            raise TimeoutException(
                f"Could not open {tab_text} tab: TimeoutException: Message: "
                f"{ready_css} never appeared"
            ) from exc
    return True


def parse_finance_payment_onchange_contact(onchange: str) -> str:
    """Extract contactid=NNN from ddlFinancePaymentMethod onchange attribute."""
    match = re.search(r"contactid=\d+", onchange or "", flags=re.IGNORECASE)
    return match.group(0) if match else ""


def read_finance_payment_method(driver: webdriver.Chrome) -> dict[str, str | bool | list]:
    """Read Payment Source dropdown on the current policy tab."""
    driver.switch_to.default_content()
    result = driver.execute_script(
        """
        const ddlId = arguments[0];
        const ddl = document.getElementById(ddlId);
        if (!ddl) {
          return { ok: false, missing: true };
        }
        const options = [...ddl.options].map((opt) => ({
          value: (opt.value || '').trim(),
          text: (opt.text || '').trim(),
          selected: !!opt.selected,
        }));
        const selected = options.find((opt) => opt.selected) || null;
        const cls = (ddl.className || '').toLowerCase();
        return {
          ok: true,
          value: selected ? selected.value : '',
          text: selected ? selected.text : '',
          disabled: !!ddl.disabled || cls.includes('aspnetdisabled'),
          onchange: ddl.getAttribute('onchange') || '',
          options,
        };
        """,
        FINANCE_PAYMENT_METHOD_ID,
    )
    if not isinstance(result, dict) or not result.get("ok"):
        return {"ok": False, "missing": True, "value": "", "text": "", "disabled": False}
    return result


def open_financing_tab_for_payment_source(
    driver: webdriver.Chrome,
    stop_event=None,
) -> str:
    """Open Financing tab (Details fallback) so Payment Source ddl is visible."""
    driver.switch_to.default_content()
    ready_css = f"#{FINANCE_PAYMENT_METHOD_ID}"
    for tab in ("Financing", "Details"):
        try:
            open_policy_tab(driver, tab, ready_css=ready_css, timeout=25)
            return tab
        except TimeoutException:
            continue
    raise TimeoutException(
        f"Payment Source dropdown #{FINANCE_PAYMENT_METHOD_ID} not found on Financing or Details"
    )


def set_finance_payment_method(
    driver: webdriver.Chrome,
    quote_id: str,
    target_value: str,
    stop_event=None,
) -> tuple[bool, str]:
    """Set Payment Source via ddlFinancePaymentMethod_change (unlocks if disabled)."""
    target = (target_value or "").strip()
    if not target:
        return False, "Payment Source target value is empty"

    driver.switch_to.default_content()
    prep = driver.execute_script(
        """
        const ddlId = arguments[0];
        const target = String(arguments[1] || '').trim();
        const ddl = document.getElementById(ddlId);
        if (!ddl) {
          return { ok: false, message: 'ddlFinancePaymentMethod not found' };
        }
        ddl.removeAttribute('disabled');
        try { ddl.classList.remove('aspNetDisabled'); } catch (e) {}
        const options = [...ddl.options];
        const selected = options.find((opt) => opt.selected) || null;
        const match = options.find((opt) => {
          const v = (opt.value || '').trim();
          const t = (opt.text || '').trim();
          return v === target || t === target;
        });
        if (!match) {
          return {
            ok: false,
            message: `Payment Source option not found: ${target}`,
          };
        }
        if (selected && (selected.value || '').trim() === (match.value || '').trim()) {
          return {
            ok: true,
            alreadySet: true,
            value: (match.value || '').trim(),
            text: (match.text || match.value || '').trim(),
          };
        }
        const onchange = ddl.getAttribute('onchange') || '';
        const contactMatch = onchange.match(/contactid=\\d+/i);
        if (!contactMatch) {
          return { ok: false, message: 'could not parse contactid from onchange' };
        }
        if (typeof ddlFinancePaymentMethod_change !== 'function') {
          return { ok: false, message: 'ddlFinancePaymentMethod_change missing' };
        }
        return {
          ok: true,
          alreadySet: false,
          value: (match.value || '').trim(),
          text: (match.text || match.value || '').trim(),
          previousText: selected ? (selected.text || selected.value || '').trim() : '',
          contact: contactMatch[0],
        };
        """,
        FINANCE_PAYMENT_METHOD_ID,
        target,
    )
    if not isinstance(prep, dict) or not prep.get("ok"):
        return False, str((prep or {}).get("message") or "Payment Source update failed")

    if prep.get("alreadySet"):
        label = str(prep.get("text") or prep.get("value") or target)
        return True, f"Payment Source already {label}"

    value_json = json.dumps(str(prep["value"]))
    contact_json = json.dumps(str(prep["contact"]))
    pid_json = json.dumps(str(quote_id))
    driver.execute_script(
        f"""
        var ddl = document.getElementById('{FINANCE_PAYMENT_METHOD_ID}');
        ddl.removeAttribute('disabled');
        try {{ ddl.classList.remove('aspNetDisabled'); }} catch (e) {{}}
        ddl.value = {value_json};
        ddlFinancePaymentMethod_change(ddl, {contact_json}, {pid_json});
        """,
    )
    _wait_ajax_settle(driver, stop_event=stop_event)

    after = read_finance_payment_method(driver)
    if (after.get("value") or "").strip() != str(prep.get("value") or "").strip():
        got = after.get("text") or after.get("value") or "(unknown)"
        return False, f"Payment Source did not stick — still {got}"
    label = str(prep.get("text") or prep.get("value") or target)
    prev = str(prep.get("previousText") or "").strip()
    if prev:
        return True, f"Payment Source set to {label} (was {prev})"
    return True, f"Payment Source set to {label}"


def restore_finance_payment_method(
    driver: webdriver.Chrome,
    quote_id: str,
    snapshot: dict[str, str | bool | list] | None,
    stop_event=None,
) -> tuple[bool, str]:
    """Restore Payment Source to pre-auth snapshot when PrivateCompany1 changed it."""
    if not snapshot or snapshot.get("missing"):
        return True, "No Payment Source snapshot — skipped restore"
    original_value = str(snapshot.get("value") or "").strip()
    if not original_value:
        return True, "Empty Payment Source snapshot — skipped restore"

    try:
        open_financing_tab_for_payment_source(driver, stop_event=stop_event)
    except TimeoutException as exc:
        return False, f"Could not open tab for Payment Source restore: {short_error(exc)}"

    current = read_finance_payment_method(driver)
    if (current.get("value") or "").strip() == original_value:
        label = str(current.get("text") or original_value)
        return True, f"Payment Source unchanged ({label})"

    ok, msg = set_finance_payment_method(
        driver, quote_id, original_value, stop_event=stop_event
    )
    if not ok:
        return False, f"Payment Source restore failed: {msg}"
    # 2026-12-04 (Owner): "remember the source on file before the payment and change it back" - prove it went back.
    after = read_finance_payment_method(driver)
    if (after.get("value") or "").strip() != original_value:
        return False, (f"Payment Source restore did not stick: wanted {snapshot.get('text') or original_value}, "
                       f"PrivateCompany1 shows {after.get('text') or after.get('value') or '(blank)'}")
    return True, f"Restored Payment Source: {msg}"


def _click_radwindow_ok(driver: webdriver.Chrome, timeout: float = 8.0) -> str | None:
    driver.switch_to.default_content()
    end = time.time() + timeout
    while time.time() < end:
        clicked = driver.execute_script(
            """
            function visible(el) {
              if (!el) return false;
              const st = window.getComputedStyle(el);
              if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
              const r = el.getBoundingClientRect();
              return r.width > 0 && r.height > 0;
            }
            const inners = [...document.querySelectorAll(
              'span.rwInnerSpan, a.rwPopupButton span, .rwDialogPopup span'
            )];
            for (const span of inners) {
              if ((span.textContent || '').trim() !== 'OK') continue;
              const btn = span.closest('a.rwPopupButton, button, a, input') || span.parentElement;
              if (!btn || !visible(btn)) continue;
              try { btn.click(); return 'dom-ok'; } catch (e) {}
            }
            const wins = [...document.querySelectorAll(
              '.RadWindow, [id*="RadWindowWrapper"], .rwDialogPopup, .rwTable'
            )];
            for (const win of wins) {
              if (!visible(win)) continue;
              const cand = [...win.querySelectorAll('a, button, span, input')].find(el => {
                const t = (el.value || el.textContent || '').replace(/\\s+/g, ' ').trim();
                return t === 'OK' && visible(el);
              });
              if (!cand) continue;
              try { cand.click(); return 'window-ok'; } catch (e) {}
            }
            return null;
            """
        )
        if clicked:
            short_pause(0.4)
            return str(clicked)
        short_pause(0.25)
    return None


def _read_visible_dialog_text(driver: webdriver.Chrome) -> str:
    texts = driver.execute_script(
        """
        function visible(el) {
          if (!el) return false;
          const st = window.getComputedStyle(el);
          if (!st || st.display === 'none' || st.visibility === 'hidden') return false;
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        }
        const nodes = [...document.querySelectorAll(
          '.RadWindow .rwDialogText, .RadWindow .rwWindowContent, .rwDialogPopup, .alert, .notice, [role="alert"]'
        )];
        return nodes
          .filter(visible)
          .map(n => (n.innerText || n.textContent || '').replace(/\\s+/g, ' ').trim())
          .filter(Boolean);
        """
    ) or []
    return " | ".join(texts)


# ---------------------------------------------------------------------------
# Auth Cron domain steps (recovered from test1.exe)
# ---------------------------------------------------------------------------


def short_error(exc: Exception | str) -> str:
    text = str(exc).split("Stacktrace:")[0].strip()
    text = " ".join(text.split())
    if len(text) > 180:
        text = text[:177] + "..."
    return text or "unknown error"


def loader_wait(driver: webdriver.Chrome, timeout: int = 20) -> None:
    try:
        WebDriverWait(driver, timeout).until(
            EC.invisibility_of_element_located((By.XPATH, LOADER_XPATH))
        )
    except TimeoutException:
        pass


def type_amount(amt_input, amount) -> None:
    amt_input.click()
    amt_input.clear()
    for ch in str(amount):
        amt_input.send_keys(ch)
        time.sleep(random.uniform(0.08, 0.2))


def _scroll_payments_grid(driver: webdriver.Chrome) -> None:
    try:
        grid = driver.find_element(By.CSS_SELECTOR, f"#{PAYMENTS_GRID_DATA_ID}")
        driver.execute_script(
            "arguments[0].scrollTop = arguments[0].scrollHeight;",
            grid,
        )
        time.sleep(0.3)
        driver.execute_script("arguments[0].scrollTop = 0;", grid)
        time.sleep(0.2)
    except Exception:
        pass


def _grid_cell_text(cols: list, index: int) -> str:
    if index >= len(cols):
        return ""
    return cols[index].text.strip()


def fetch_table_rows(driver: webdriver.Chrome) -> list[dict]:
    wait_for(driver).until(
        EC.presence_of_all_elements_located((By.XPATH, PAYMENT_ROWS_XPATH))
    )
    _scroll_payments_grid(driver)
    rows = driver.find_elements(By.XPATH, PAYMENT_ROWS_XPATH)
    data: list[dict] = []
    for row in rows:
        cols = row.find_elements(By.TAG_NAME, "td")
        if len(cols) <= PAYMENTS_COL_STATUS:
            continue
        edit_link = None
        try:
            edit_link = row.find_element(By.CSS_SELECTOR, "a[title='Edit Payment']")
        except NoSuchElementException:
            pass
        amount_raw = _grid_cell_text(cols, PAYMENTS_COL_AMOUNT)
        data.append(
            {
                "Date": _grid_cell_text(cols, PAYMENTS_COL_DATE),
                "Type": _grid_cell_text(cols, PAYMENTS_COL_TYPE),
                "Amount": amount_raw,
                "Status": _grid_cell_text(cols, PAYMENTS_COL_STATUS),
                "Payment Method": _grid_cell_text(cols, PAYMENTS_COL_METHOD),
                "AccountNumLast4": _grid_cell_text(cols, PAYMENTS_COL_LAST4),
                "edit_link": edit_link,
            }
        )
    return data


def _row_compare_key(row: dict) -> tuple:
    return tuple(
        (key, str(row.get(key, "")))
        for key in (
            "Date",
            "Type",
            "Amount",
            "Status",
            "Payment Method",
            "AccountNumLast4",
        )
    )


def find_new_payment_row(old_data: list[dict], new_data: list[dict]) -> dict | None:
    """The payment row that appeared (or changed) since before Authorize.

    2026-11-09 (A1): counted per identical row, so a second row identical to an older
    one (same day, amount and status) is still seen as new. Before, such a row was
    missed and the status came from get_valid_status, which reads ANY row in the grid.
    """
    remaining: dict[tuple, int] = {}
    for d in old_data:
        key = _row_compare_key(d)
        remaining[key] = remaining.get(key, 0) + 1
    added_or_changed: list[dict] = []
    for d in new_data:
        key = _row_compare_key(d)
        if remaining.get(key, 0) > 0:
            remaining[key] -= 1
        else:
            added_or_changed.append(d)
    return added_or_changed[-1] if added_or_changed else None


def compare_and_print(old_data: list[dict], new_data: list[dict]) -> str | None:
    row = find_new_payment_row(old_data, new_data)
    if row is None:
        return None
    return row.get("Status") or "Not Processed"


def _status_is_settled(raw_status: str) -> bool:
    """True when the new row's status is a real answer (not blank, not "Not Processed")."""
    low = (raw_status or "").strip().lower()
    return bool(low) and "not processed" not in low


def get_valid_status(driver: webdriver.Chrome) -> str | None:
    try:
        rows = wait_for(driver).until(
            EC.presence_of_all_elements_located((By.XPATH, PAYMENT_ROWS_XPATH))
        )
        for row in rows:
            text = row.text.strip()
            if "Not Processed" in text:
                return "Not Processed"
            if "Declined" in text:
                return "Declined"
            if "Processed" in text:
                return "Processed"
    except Exception:
        return None
    return None


def format_available_methods(options: list[str]) -> str:
    """Human-readable Method Source values present on the policy."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in options:
        label = (raw or "").strip()
        key = label.lower()
        if not label or key in METHOD_SOURCE_PLACEHOLDERS or key in seen:
            continue
        seen.add(key)
        cleaned.append(label)
    return "; ".join(cleaned) if cleaned else "(none)"


def method_source_options(driver: webdriver.Chrome) -> list[str]:
    """Return available Method Source option values (and visible text)."""
    select = Select(driver.find_element(By.NAME, "ddlMethodSource"))
    values: list[str] = []
    for opt in select.options:
        val = (opt.get_attribute("value") or "").strip()
        text = (opt.text or "").strip()
        label = val or text
        if label and label.lower() not in METHOD_SOURCE_PLACEHOLDERS:
            values.append(label)
    return values


def is_duplicate_dialog_message(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(phrase in low for phrase in DUPLICATE_DIALOG_PHRASES)


def _type_is_refund(payment_type: str) -> bool:
    return "refund" in (payment_type or "").strip().lower()


def _status_is_processed(status: str) -> bool:
    text = (status or "").strip().lower()
    if not text:
        return False
    if "not processed" in text:
        return False
    return "processed" in text


def _status_is_declined(status: str) -> bool:
    return "decline" in (status or "").strip().lower()


def _status_is_not_processed(status: str) -> bool:
    return "not processed" in (status or "").strip().lower()


def _parse_row_date(raw: str) -> datetime | None:
    try:
        return parse_payment_date(raw)
    except ValueError:
        return None


def is_same_day(grid_date: str, today: str) -> bool:
    return payment_dates_match(grid_date, today)


def is_yesterday(grid_date: str, today: str | None = None) -> bool:
    today_dt = parse_payment_date(today or today_payment_date())
    row_dt = _parse_row_date(grid_date)
    if row_dt is None:
        return False
    return row_dt.date() == (today_dt.date() - timedelta(days=1))


def is_in_processed_lookup_window(
    grid_date: str,
    today: str,
    days_back: int = RECENT_PAYMENT_DAYS,
) -> bool:
    row_dt = _parse_row_date(grid_date)
    today_dt = parse_payment_date(today)
    if row_dt is None:
        return False
    earliest = today_dt.date() - timedelta(days=days_back)
    latest = today_dt.date() - timedelta(days=1)
    return earliest <= row_dt.date() <= latest


def is_in_refund_lookup_window(
    grid_date: str,
    today: str,
    days_back: int = RECENT_PAYMENT_DAYS,
) -> bool:
    row_dt = _parse_row_date(grid_date)
    today_dt = parse_payment_date(today)
    if row_dt is None:
        return False
    earliest = today_dt.date() - timedelta(days=days_back)
    return earliest <= row_dt.date() <= today_dt.date()


def collect_on_file_cc_last4s(grid_rows: list[dict]) -> set[str]:
    last4s: set[str] = set()
    for row in grid_rows:
        method = (row.get("Payment Method") or "").lower()
        if "credit card" not in method:
            continue
        last4 = normalize_last4(row.get("AccountNumLast4", ""))
        if last4:
            last4s.add(last4)
    return last4s


def _edit_row_eligible(
    row: dict,
    on_file_last4s: set[str],
    method_source: str,
) -> bool:
    if (method_source or "").strip() != "Credit Card":
        return False
    if not _status_is_not_processed(row.get("Status", "")):
        return False
    if "credit card" not in (row.get("Payment Method") or "").lower():
        return False
    last4 = normalize_last4(row.get("AccountNumLast4", ""))
    return bool(last4 and last4 in on_file_last4s)


def _format_row_amount(row: dict) -> str:
    amount = normalize_amount(row.get("Amount", ""))
    return f"${amount}" if amount else (row.get("Amount") or "").strip()


def format_same_day_processed(row: dict, today: str) -> str:
    date_txt = normalize_payment_date(row.get("Date") or today)
    type_txt = row.get("Type") or "Payment"
    amount_txt = _format_row_amount(row)
    status_txt = row.get("Status") or "Processed"
    return (
        f"Already Processed — {type_txt} {amount_txt} on {date_txt} "
        f"({status_txt}). Skipped."
    )


def format_same_day_declined(row: dict, today: str) -> str:
    date_txt = normalize_payment_date(row.get("Date") or today)
    type_txt = row.get("Type") or "Payment"
    amount_txt = _format_row_amount(row)
    status_txt = row.get("Status") or "Declined"
    return (
        f"Payment already on file for today — {type_txt} {amount_txt} on {date_txt} "
        f"({status_txt}). Skipped."
    )


def format_recent_processed_skip(row: dict, today: str | None = None) -> str:
    today = today or today_payment_date()
    date_raw = row.get("Date") or today
    date_txt = normalize_payment_date(date_raw) if date_raw else today
    type_txt = row.get("Type") or "Payment"
    amount_txt = _format_row_amount(row)
    if is_yesterday(date_raw, today):
        return (
            f"Payment made yesterday — {type_txt} {amount_txt} on {date_txt}. Skipped."
        )
    return f"Payment made on {date_txt} — {type_txt} {amount_txt}. Skipped."


def format_recent_refund_skip(row: dict) -> str:
    date_txt = normalize_payment_date(row.get("Date") or today_payment_date())
    type_txt = row.get("Type") or "Refund"
    amount_txt = _format_row_amount(row)
    return f"Refund recently on file — {type_txt} {amount_txt} on {date_txt}. Skipped."


def scan_payment_action(
    grid_rows: list[dict],
    method_source: str,
    today: str | None = None,
    days_back: int = RECENT_PAYMENT_DAYS,
    *,
    allow_recent_payment_apply: bool = False,
) -> tuple[str, dict | None]:
    today = today or today_payment_date()
    on_file_last4s = collect_on_file_cc_last4s(grid_rows)

    same_day_rows = [
        row
        for row in grid_rows
        if is_same_day(row.get("Date", ""), today)
        and not _type_is_refund(row.get("Type", ""))
    ]

    if not allow_recent_payment_apply:
        for row in same_day_rows:
            if _status_is_processed(row.get("Status", "")):
                return "skip_processed", row
        for row in same_day_rows:
            if _status_is_declined(row.get("Status", "")):
                return "skip_declined", row

    for row in same_day_rows:
        if _edit_row_eligible(row, on_file_last4s, method_source):
            return "edit_authorize", row

    if not allow_recent_payment_apply:
        best_processed: dict | None = None
        best_processed_dt: datetime | None = None
        for row in grid_rows:
            if _type_is_refund(row.get("Type", "")):
                continue
            if not _status_is_processed(row.get("Status", "")):
                continue
            if not is_in_processed_lookup_window(row.get("Date", ""), today, days_back):
                continue
            row_dt = _parse_row_date(row.get("Date", ""))
            if row_dt and (best_processed_dt is None or row_dt > best_processed_dt):
                best_processed = row
                best_processed_dt = row_dt
        if best_processed is not None:
            return "skip_recent_processed", best_processed

        best_refund: dict | None = None
        best_refund_dt: datetime | None = None
        for row in grid_rows:
            if not _type_is_refund(row.get("Type", "")):
                continue
            if not is_in_refund_lookup_window(row.get("Date", ""), today, days_back):
                continue
            row_dt = _parse_row_date(row.get("Date", ""))
            if row_dt and (best_refund_dt is None or row_dt > best_refund_dt):
                best_refund = row
                best_refund_dt = row_dt
        if best_refund is not None:
            return "skip_recent_refund", best_refund

    return "add_payment", None


def has_method_source(driver: webdriver.Chrome, method_name: str) -> bool:
    """True if method_name appears as a Method Source option (value or text)."""
    target = (method_name or "").strip().lower()
    if not target:
        return False
    select = Select(driver.find_element(By.NAME, "ddlMethodSource"))
    for opt in select.options:
        val = (opt.get_attribute("value") or "").strip().lower()
        text = (opt.text or "").strip().lower()
        if target == val or target == text:
            return True
    return False


def open_payments_tab_legacy(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    stop_event=None,
) -> None:
    """Original Auth Cron Payments tab opener (ul/li span text)."""
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            long_wait = WebDriverWait(driver, 25)
            btn = long_wait.until(
                EC.element_to_be_clickable((By.XPATH, PAYMENTS_TAB_XPATH))
            )
            btn.click()
            long_wait.until(
                EC.presence_of_element_located((By.XPATH, PAYMENT_ROWS_XPATH))
            )
            dynamic_pause(driver, "after payments tab", kind="postback", stop_event=stop_event)
            return
        except (TimeoutException, StaleElementReferenceException, WebDriverException) as exc:
            last_err = exc
            dynamic_pause(driver, "payments tab retry", kind="postback", stop_event=stop_event)
            try:
                driver.refresh()
            except Exception:
                pass
            dynamic_pause(driver, "after payments refresh", kind="page", stop_event=stop_event)
            try:
                open_policy_tab(
                    driver,
                    "Payments",
                    ready_css=f"#{PAYMENTS_GRID_DATA_ID}",
                )
                return
            except Exception as exc2:
                last_err = exc2
    raise TimeoutException(
        f"Could not open Payments tab: {short_error(last_err or 'unknown')}"
    )


def _fill_and_submit_payment_dialog(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    amount: str,
    payment_type: str,
    method_source: str,
    worker_id: int,
    policy_no: str,
    logger: logging.Logger,
    payment_source_snapshot: dict | None = None,
    cards_on_file: list[dict[str, str]] | None = None,
    stop_event=None,
) -> tuple[bool, str, str]:
    """Fill Add/Edit payment iframe and click btnProcess. Returns (submitted, skip_msg, available_methods).

    stop_event (2026-12-05): checked one last time right before the Authorize click - a stop that arrives
    while the form is being filled ends the row with nothing submitted (12/05: <QUOTE_IDS> were
    stopped 1-3 s AFTER the click and their results were never read)."""
    submitted = False
    clicked_authorize = False
    for ret_ in range(1, 4):
        try:
            pay_btn = wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//select[@name='ddlPaymentType']")
                )
            )
            ActionChains(driver).move_to_element(pay_btn).click().perform()
            wait.until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        f"//select[@name='ddlPaymentType']//option[@value='{payment_type}']",
                    )
                )
            ).click()
            loader_wait(driver)
            dynamic_pause(driver, "after payment type", kind="postback")

            wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//select[@name='ddlMethodSource']")
                )
            )
            available = method_source_options(driver)
            if not has_method_source(driver, method_source):
                logger.info(
                    "[Worker %s] No '%s' for %s. Options: %s. Skipping.",
                    worker_id,
                    method_source,
                    policy_no,
                    available,
                )
                raise MethodSourceUnavailable(method_source, available)

            method_el = wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//select[@name='ddlMethodSource']")
                )
            )
            ActionChains(driver).move_to_element(method_el).click().perform()
            dynamic_pause(driver, kind="ui")
            wait.until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        f"//select[@name='ddlMethodSource']//option[@value='{method_source}']",
                    )
                )
            ).click()
            loader_wait(driver)
            dynamic_pause(driver, "after method source", kind="postback")

            if (method_source or "").strip() == DEFAULT_METHOD_SOURCE:
                method_type_opts = wait_for_cc_method_type_options(driver)
                chosen = pick_method_type_token(
                    payment_source_snapshot,
                    method_type_opts,
                    cards_on_file=cards_on_file,
                )
                if not chosen:
                    labels = [
                        (o.get("text") or o.get("value") or "").strip()
                        for o in method_type_opts
                        if (o.get("text") or o.get("value") or "").strip()
                    ]
                    raise MethodTypeUnavailable(labels)
                method_type_el = wait.until(
                    EC.element_to_be_clickable(
                        (By.XPATH, "//select[@name='ddlMethodType']")
                    )
                )
                Select(method_type_el).select_by_value(chosen)
                loader_wait(driver)
                dynamic_pause(driver, "after method type", kind="postback")
                fin_label = (payment_source_snapshot or {}).get("text") or ""
                picked_label = next(
                    (
                        (o.get("text") or "").strip()
                        for o in method_type_opts
                        if (o.get("value") or "").strip() == chosen
                    ),
                    chosen,
                )
                logger.info(
                    "[Worker %s] Method type %s (value=%s); financing=%s; "
                    "unexpired_cc=%s",
                    worker_id,
                    picked_label,
                    chosen,
                    fin_label,
                    sum(
                        1
                        for c in (cards_on_file or [])
                        if c.get("kind") == "CC" and c.get("expired") == "No"
                    ),
                )

            amt_input = wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//input[@id='rntPaymentAmount']")
                )
            )
            type_amount(amt_input, amount)
            loader_wait(driver)

            payment_select = Select(driver.find_element(By.NAME, "ddlPaymentType"))
            if payment_select.first_selected_option.get_attribute("value") != payment_type:
                payment_select.select_by_value(payment_type)
                loader_wait(driver)

            method_select = Select(driver.find_element(By.NAME, "ddlMethodSource"))
            if method_select.first_selected_option.get_attribute("value") != method_source:
                method_select.select_by_value(method_source)
                loader_wait(driver)

            if (method_source or "").strip() == DEFAULT_METHOD_SOURCE:
                method_type_opts = read_method_type_options(driver)
                chosen = pick_method_type_token(
                    payment_source_snapshot,
                    method_type_opts,
                    cards_on_file=cards_on_file,
                )
                if chosen:
                    type_select = Select(driver.find_element(By.NAME, "ddlMethodType"))
                    if (
                        type_select.first_selected_option.get_attribute("value")
                        != chosen
                    ):
                        type_select.select_by_value(chosen)
                        loader_wait(driver)

            dynamic_pause(driver, "before authorize", kind="postback")

            amt_input = wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//input[@id='rntPaymentAmount']")
                )
            )
            current_amount = (amt_input.get_attribute("value") or "").strip()
            if current_amount != str(amount):
                type_amount(amt_input, amount)

            authorize_btn = wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//input[@name='btnProcess']")
                )
            )
            if stop_event is not None and stop_event.is_set():
                raise StopRequested("Stop requested before Authorize - nothing submitted")
            # 2026-11-09 (A4): once Authorize is clicked the card may be charged -
            # never refill the form or click again in this loop (see the except below).
            clicked_authorize = True
            try:
                ActionChains(driver).move_to_element(authorize_btn).click().perform()
            except ElementClickInterceptedException:
                clicked_authorize = False   # an intercepted click never reaches PrivateCompany1
                raise
            loader_wait(driver)
            alert_text = dismiss_alerts(driver, timeout=1.5)
            if alert_text and is_duplicate_dialog_message(alert_text):
                return False, alert_text.strip(), ""
            submitted = True
            break
        except StopRequested:
            raise   # never retried as a fill failure; raised only before the Authorize click
        except MethodSourceUnavailable as exc:
            on_file = format_available_methods(exc.available)
            skip_msg = f"Skipped: no {method_source}"
            if on_file != "(none)":
                skip_msg = f"{skip_msg} (on file: {on_file})"
            return False, skip_msg, on_file
        except MethodTypeUnavailable as exc:
            on_file = format_available_methods(exc.available)
            skip_msg = "Skipped: no Credit Card method token"
            if on_file != "(none)":
                skip_msg = f"{skip_msg} (on file: {on_file})"
            return False, skip_msg, on_file
        except Exception as exc:
            if clicked_authorize:
                logger.warning(
                    "[Worker %s] Error after the Authorize click (%s) - reading the result, "
                    "NOT clicking Authorize again",
                    worker_id,
                    short_error(exc),
                )
                return True, "", ""
            logger.warning(
                "[Worker %s] Fill/submit attempt %s/3 failed: %s",
                worker_id,
                ret_,
                short_error(exc),
            )
            dynamic_pause(driver, "fill submit retry", kind="postback")
    return submitted, "", ""


def _poll_authorization_result(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    old_data: list[dict],
    was_available_: int,
    amount: str,
    worker_id: int,
    logger: logging.Logger,
    stop_event,
    heartbeat=None,
) -> str:
    dynamic_pause(driver, kind="ui", stop_event=stop_event)
    status_ = "Unknown"
    finished = False
    amount_reclicked = False   # 2026-11-09 (A4): at most one Authorize re-click per row

    for ter_ in range(1, 11):
        if stop_event is not None and stop_event.is_set():
            raise StopRequested("Stop requested")
        if heartbeat is not None:   # 2026-12-05: a long result read is work, not a stalled run
            try:
                heartbeat()
            except Exception:  # noqa: BLE001 - a heartbeat must never break the result read
                pass
        handle_error = False
        try:
            logger.info("[Worker %s] Checking result (%s/10)...", worker_id, ter_)
            current_ele_ = wait.until(
                EC.presence_of_all_elements_located((By.XPATH, PAYMENT_ROWS_XPATH))
            )
            current_available_ = len(current_ele_)
            new_data = fetch_table_rows(driver)
            new_row = find_new_payment_row(old_data, new_data)
            if new_row is not None or was_available_ < current_available_:
                # 2026-11-09 (A1): only the NEW row decides, and "Not Processed" or blank
                # is never reported as Processed (it used to be rewritten to "Processed").
                raw = ((new_row or {}).get("Status") or "").strip()
                logger.info(
                    "[Worker %s] New payment row status (raw): %s",
                    worker_id,
                    raw or "(blank)",
                )
                if raw and is_duplicate_dialog_message(raw):
                    return raw
                if _status_is_settled(raw):
                    return raw
                return _recheck_not_processed_row(
                    driver, old_data, raw, worker_id, logger, stop_event
                )
            handle_error = True
        except Exception as exc:
            logger.warning(
                "[Worker %s] Result check error: %s",
                worker_id,
                short_error(exc),
            )
            handle_error = True

        if not handle_error:
            continue

        alert_text = dismiss_alerts(driver, timeout=0.75)
        if alert_text and is_duplicate_dialog_message(alert_text):
            return alert_text.strip()

        try:
            frame_ele = WebDriverWait(driver, 5).until(
                EC.presence_of_element_located(
                    (By.XPATH, "//iframe[@name='AddEditPaymentDialog']")
                )
            )
            driver.switch_to.frame(frame_ele)

            try:
                declined_ = driver.find_element(
                    By.XPATH, '//span[@id="lblErrorMessage"]'
                ).text
            except NoSuchElementException:
                declined_ = ""

            for _ in range(3):
                try:
                    save_btn = WebDriverWait(driver, 10).until(
                        EC.element_to_be_clickable(
                            (By.XPATH, '//input[@name="btnSave"]')
                        )
                    )
                    save_btn.click()
                    _wait_ajax_settle(driver, stop_event=stop_event)
                    break
                except Exception:
                    continue

            declined_l = (declined_ or "").lower()
            if "decline" in declined_l and not is_duplicate_dialog_message(declined_):
                return (declined_ or "").strip() or "Declined"
            if is_duplicate_dialog_message(declined_):
                return (declined_ or "").strip() or "Duplicate Transaction"
            if "Enter an Amount Greater than $0" in (declined_ or ""):
                # 2026-11-09 (A4): re-click Authorize at most once, and only when the
                # Payments grid shows no new payment row (otherwise read that row instead).
                if amount_reclicked:
                    return "Error: PrivateCompany1 rejected the amount twice - not submitted again"
                driver.switch_to.default_content()
                grid_now = fetch_table_rows(driver)
                if len(grid_now) > was_available_ or compare_and_print(old_data, grid_now) is not None:
                    logger.warning(
                        "[Worker %s] Amount message, but a new payment row is already in the grid "
                        "- not clicking Authorize again",
                        worker_id,
                    )
                    continue
                frame_ele = WebDriverWait(driver, 5).until(
                    EC.presence_of_element_located(
                        (By.XPATH, "//iframe[@name='AddEditPaymentDialog']")
                    )
                )
                driver.switch_to.frame(frame_ele)
                amount_reclicked = True
                amt_input = wait.until(
                    EC.element_to_be_clickable(
                        (By.XPATH, "//input[@id='rntPaymentAmount']")
                    )
                )
                type_amount(amt_input, amount)
                dynamic_pause(driver, "after amount re-entry", kind="postback", stop_event=stop_event)
                authorize_btn = wait.until(
                    EC.element_to_be_clickable(
                        (By.XPATH, "//input[@name='btnProcess']")
                    )
                )
                ActionChains(driver).move_to_element(authorize_btn).click().perform()
                loader_wait(driver)
            elif declined_:
                return (declined_ or "").strip()[:120] or "Unknown error"
        except Exception as exc:
            logger.warning(
                "[Worker %s] Error dialog handling: %s",
                worker_id,
                short_error(exc),
            )

        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        dynamic_pause(driver, "result poll", kind="postback", stop_event=stop_event)

    if not finished:
        return (
            status_
            if status_ != "Unknown"
            else "Error: timed out waiting for result"
        )
    return str(status_)


def _recheck_not_processed_row(
    driver: webdriver.Chrome,
    old_data: list[dict],
    raw: str,
    worker_id: int,
    logger: logging.Logger,
    stop_event,
) -> str:
    """Re-read the grid a few times when the new row says "Not Processed" or is blank.

    Logs the raw status every time, so the logs show whether PrivateCompany1 ever moves such a
    row to Processed by itself. Still unsettled at the end -> "Not Confirmed: ...".
    """
    for attempt in range(1, NOT_PROCESSED_RECHECKS + 1):
        if stop_event is not None and stop_event.is_set():
            raise StopRequested("Stop requested")
        time.sleep(NOT_PROCESSED_RECHECK_SECONDS)
        try:
            driver.switch_to.default_content()
            row = find_new_payment_row(old_data, fetch_table_rows(driver))
        except Exception as exc:
            logger.warning(
                "[Worker %s] Re-check %s/%s of the new payment row failed: %s",
                worker_id,
                attempt,
                NOT_PROCESSED_RECHECKS,
                short_error(exc),
            )
            continue
        if row is not None:
            raw = (row.get("Status") or "").strip()
        logger.info(
            "[Worker %s] Re-check %s/%s new payment row status (raw): %s",
            worker_id,
            attempt,
            NOT_PROCESSED_RECHECKS,
            raw or "(blank)",
        )
        if _status_is_settled(raw):
            return raw
    return (
        f"{NOT_CONFIRMED_PREFIX}: PrivateCompany1 shows the new payment as "
        f"'{raw or 'blank'}' after {NOT_PROCESSED_RECHECKS} re-checks"
    )


def _one_line(text: str, limit: int = 200) -> str:
    return " ".join((text or "").split())[:limit]


def _gateway_tail(text: str) -> str:
    raw = (text or "").strip()
    for marker in (
        "ERROR Processing Payment Authorization!",
        "The transaction was unsuccessful. - ",
        "The transaction was unsuccessful.",
    ):
        if marker in raw:
            tail = raw.split(marker, 1)[-1].strip()
            if tail:
                return _one_line(tail)
    return _one_line(raw)


def _skip_no_method_detail(text: str, method: str) -> tuple[str, str]:
    low = text.lower()
    if "(on file:" in low:
        start = low.index("(on file:")
        on_file = text[start:].strip()
        inner = on_file.replace("(on file:", "").replace(")", "").strip()
        detail = f"No {method} on file ({inner})" if inner else f"No {method} on file"
    else:
        detail = f"No {method} on file"
    if "credit card" in low:
        return "NO_CC_ON_FILE", detail
    if "paper check" in low:
        return "NO_PAPER_CHECK_ON_FILE", detail
    return "NO_PAYMENT_METHOD", detail


def parse_auth_reason(raw: str) -> tuple[str, str, str]:
    """Return (status, reason_code, reason_detail) for a CRM/skip message."""
    text = (raw or "").strip()
    low = text.lower()
    tail = _gateway_tail(text)

    if "authorization safety limit" in low or "exceeds cap limited price" in low:
        return "skipped", "AMOUNT_EXCEEDS_LIMIT", _one_line(text)

    if low.startswith("skipped: no "):
        if "credit card" in low:
            code, detail = _skip_no_method_detail(text, "Credit Card")
            return "skipped", code, detail
        if "paper check" in low:
            code, detail = _skip_no_method_detail(text, "Paper Check")
            return "skipped", code, detail
        return "skipped", "NO_PAYMENT_METHOD", _one_line(text.replace("Skipped:", "").strip())

    # 2026-11-09 (A1): must come before every "processed" check below, because
    # "not processed" contains the word "processed".
    if low.startswith(NOT_CONFIRMED_PREFIX.lower()) or low in ("not processed", "none"):
        return "not_confirmed", "NOT_CONFIRMED", _one_line(text) or "Not Processed"

    if low.startswith("already processed"):
        return "duplicate", "ALREADY_PROCESSED_TODAY", _one_line(text)

    if low.startswith("payment already on file for today"):
        return "skipped", "PAYMENT_ALREADY_TODAY", _one_line(text)

    if low.startswith("payment made yesterday") or low.startswith("payment made on"):
        return "skipped", "RECENT_PAYMENT", _one_line(text)

    if low.startswith("refund recently on file"):
        return "skipped", "RECENT_REFUND", _one_line(text)

    if low.startswith("edited existing payment"):
        if "decline" in low:
            return "declined", "EDIT_DECLINED", _one_line(text)
        return "processed", "EDIT_PROCESSED", _one_line(text)

    if is_duplicate_dialog_message(text) or "duplicate transaction" in low:
        detail = tail if tail else "Duplicate transaction submitted"
        return "duplicate", "DUPLICATE_GATEWAY", detail

    if "credit card has expired" in low or "card has expired" in low:
        return "auth_error", "CARD_EXPIRED", tail or "Credit card has expired"

    if "card number is invalid" in low or "invalid card" in low:
        return "auth_error", "CARD_INVALID", tail or "Invalid card number"

    if "transaction was unsuccessful" in low:
        detail = tail or _one_line(text)
        issuer_in_msg = any(
            token in low or token in detail.lower()
            for token in (
                "decline",
                "declined",
                "not approved",
                "do not honor",
                "insufficient fund",
                "insufficient funds",
            )
        )
        if issuer_in_msg:
            return "declined", "DECLINED_ISSUER", detail
        return "auth_error", "AUTH_GATEWAY_OTHER", detail

    if "could not open payments tab" in low:
        return "error", "BROWSER_ERROR", _one_line(text)

    if "could not submit payment form" in low:
        return "error", "BROWSER_ERROR", "Could not submit payment form"

    if low.startswith("error:"):
        if "timeout" in low or "timed out" in low:
            return "error", "TIMEOUT", _one_line(text)
        return "error", "BROWSER_ERROR", _one_line(text)

    issuer_tokens = (
        "do not honor",
        "not approved",
        "insufficient fund",
        "insufficient funds",
        "pick up card",
        "restricted card",
    )
    if any(token in low for token in issuer_tokens):
        detail = tail if tail and tail.lower() not in ("declined",) else (_one_line(text) or "Issuer declined")
        return "declined", "DECLINED_ISSUER", detail

    if any(token in low for token in ("declined", "decline")):
        if text in ("Declined", "declined") or not tail or tail.lower() in ("declined",):
            return "declined", "DECLINED_GENERIC", "Declined"
        return "declined", "DECLINED_ISSUER", tail or _one_line(text)

    if "not processed" in low:
        return "not_confirmed", "NOT_CONFIRMED", _one_line(text)

    if any(
        token in low
        for token in (
            "processed",
            "approved",
            "authorized",
            "authorization successful",
            "payment successful",
            "success",
        )
    ):
        if text in ("Processed", "processed"):
            return "processed", "PROCESSED", "Processed"
        return "processed", "PROCESSED", tail or _one_line(text) or "Processed"

    if low.startswith("duplicate:"):
        return "duplicate", "DUPLICATE_GATEWAY", _one_line(text)

    return "declined", "DECLINED_GENERIC", _one_line(text) or "Declined"


def classify_authorization_message(message: str) -> tuple[str, str]:
    status, _, detail = parse_auth_reason(message)
    raw = (message or "").strip()
    if raw:
        display = raw
    elif status == "auth_error":
        display = f"ERROR Processing Payment Authorization!\n{detail}"
    else:
        display = detail
    return status, display


def authorize_payment(
    driver: webdriver.Chrome,
    row: dict[str, str],
    delay_seconds: float = 0,
    worker_id: int = 1,
    logger: logging.Logger | None = None,
    stop_event=None,
    payment_type: str = DEFAULT_PAYMENT_TYPE,
    method_source: str = DEFAULT_METHOD_SOURCE,
    allow_recent_payment_apply: bool = False,
    *,
    user_stopped=None,
    heartbeat=None,
) -> dict[str, str]:
    """
    Recovered Auth Cron payment path:
      policy → Payments → Add Payment → ddlPaymentType + ddlMethodSource
      (Credit Card or Paper Check) → btnProcess → read result.

    2026-12-05 (Owner: "Fix that issue too"): once Authorize is clicked the result is always read and
    recorded. A run wind-down (stop_event) no longer cuts the read short - only an explicit user Stop
    (user_stopped(), i.e. user_stop.flag) does, and then the row is recorded as Not Confirmed instead of
    being dropped. heartbeat() is called on every result check so the progress watchdog sees work.
    """
    log = logger or logging.getLogger(__name__)
    if allow_recent_payment_apply:
        log.info(
            "[Worker %s] allow_recent_payment_apply: ignoring grid recent-payment skips",
            worker_id,
        )
    quote_id = row.get("quote_id", "")
    policy_no = row.get("policy_no", "")
    amount = row.get("amount", "")
    payment_type = (payment_type or DEFAULT_PAYMENT_TYPE).strip() or DEFAULT_PAYMENT_TYPE
    method_source = (method_source or DEFAULT_METHOD_SOURCE).strip() or DEFAULT_METHOD_SOURCE
    stamp = datetime.now().strftime("%m-%d-%y %H:%M")
    wait = wait_for(driver)

    def outcome(
        status: str,
        message: str,
        reason_code: str = "",
        reason_detail: str = "",
        available_methods: str = "",
    ) -> dict[str, str]:
        return {
            "quote_id": quote_id,
            "policy_no": policy_no,
            "amount": amount,
            "status": status,
            "reason_code": reason_code,
            "reason_detail": reason_detail,
            "message": message,
            "timestamp": stamp,
            "worker_id": str(worker_id),
            "payment_type": payment_type,
            "method_source": method_source,
            "available_methods": available_methods,
        }

    _last_row: dict = {}

    def finish(
        raw_status: str,
        available_methods: str = "",
    ) -> dict[str, str]:
        status, reason_code, reason_detail = parse_auth_reason(raw_status)
        message = (raw_status or "").strip() or reason_detail
        if (
            status == "auth_error"
            and "ERROR Processing" not in message
            and reason_detail
        ):
            message = f"ERROR Processing Payment Authorization!\n{reason_detail}"
        log.info(
            "[Worker %s] Quote %s → %s · %s · %s",
            worker_id,
            quote_id,
            status,
            reason_code,
            reason_detail[:80],
        )
        res = outcome(
            status,
            message,
            reason_code=reason_code,
            reason_detail=reason_detail,
            available_methods=available_methods,
        )
        _last_row["row"] = res   # 2026-12-04: the finally block flags a failed Payment Source restore on this row
        return res

    if amount_exceeds_auth_ceiling(amount):
        return finish(format_amount_ceiling_skip(amount))

    def _finalize_auth_result(raw_status: str, *, edited: bool = False) -> dict[str, str]:
        if edited and raw_status in {"Declined", "Processed"}:
            type_txt = payment_type
            date_txt = today_payment_date()
            raw_status = (
                f"Edited existing payment — {raw_status} "
                f"({type_txt} ${amount} on {date_txt})"
            )
        return finish(raw_status)

    payment_source_snapshot: dict | None = None
    cards_on_file: list[dict[str, str]] = []
    # 2026-10-27 timeout retry (Owner OK): "before_dialog" until the Add/Edit Payment dialog is opened.
    # Only an error in that stage is marked retry_ok - nothing can have been charged yet.
    stage = "before_dialog"

    def _retryable(res: dict[str, str]) -> dict[str, str]:
        if stage == "before_dialog":
            res["retry_ok"] = True   # in-memory flag only; worker.py pops it before the row is recorded
        return res

    try:
        if stop_event is not None and stop_event.is_set():
            raise StopRequested("Stop requested")
        if not is_driver_alive(driver):
            raise BrowserSessionLost("Chrome session is not alive")

        log.info(
            "[Worker %s] Adding payment Quote %s · %s · $%s · %s / %s",
            worker_id,
            quote_id,
            policy_no,
            amount,
            payment_type,
            method_source,
        )

        open_policy(driver, quote_id, delay_seconds, stop_event)
        try:
            open_financing_tab_for_payment_source(driver, stop_event)
            payment_source_snapshot = read_finance_payment_method(driver)
            log.info(
                "[Worker %s] Payment Source snapshot: %s (%s)",
                worker_id,
                payment_source_snapshot.get("text")
                or payment_source_snapshot.get("value")
                or "(unknown)",
                payment_source_snapshot.get("value") or "",
            )
            if (method_source or "").strip() == DEFAULT_METHOD_SOURCE:
                try:
                    cards_on_file = collect_cc_methods_readonly(driver, stop_event)
                    n_valid = sum(
                        1
                        for c in cards_on_file
                        if c.get("expired") == "No"
                    )
                    log.info(
                        "[Worker %s] On-file CC scan: %s card(s), %s unexpired",
                        worker_id,
                        len(cards_on_file),
                        n_valid,
                    )
                except Exception as exc:
                    log.warning(
                        "[Worker %s] On-file CC scan skipped: %s",
                        worker_id,
                        short_error(exc),
                    )
        except TimeoutException as exc:
            log.warning(
                "[Worker %s] Payment Source snapshot skipped: %s",
                worker_id,
                short_error(exc),
            )

        open_payments_tab_legacy(driver, wait, stop_event)

        old_data = fetch_table_rows(driver)
        was_available_ = len(old_data)
        today = today_payment_date()

        action, grid_row = scan_payment_action(
            old_data,
            method_source,
            today,
            allow_recent_payment_apply=allow_recent_payment_apply,
        )
        if action == "skip_processed" and grid_row is not None:
            return finish(format_same_day_processed(grid_row, today))
        if action == "skip_declined" and grid_row is not None:
            return finish(format_same_day_declined(grid_row, today))
        if action == "skip_recent_processed" and grid_row is not None:
            return finish(format_recent_processed_skip(grid_row, today))
        if action == "skip_recent_refund" and grid_row is not None:
            return finish(format_recent_refund_skip(grid_row))

        edited = False
        stage = "dialog"   # from here on a payment may be submitted - errors are never retried
        if action == "edit_authorize" and grid_row is not None:
            edited = True
            edit_link = grid_row.get("edit_link")
            if edit_link is None:
                return finish("Error: could not open edit payment dialog")
            driver.switch_to.default_content()
            js_click(driver, edit_link)
            dynamic_pause(driver, "after edit click", kind="postback", stop_event=stop_event)
        else:
            wait.until(
                EC.element_to_be_clickable((By.XPATH, "//a[@title='Add Payment']"))
            ).click()

        frame_ele = wait.until(
            EC.presence_of_element_located(
                (By.XPATH, "//iframe[@name='AddEditPaymentDialog']")
            )
        )
        driver.switch_to.frame(frame_ele)

        submitted, skip_msg, on_file = _fill_and_submit_payment_dialog(
            driver,
            wait,
            amount,
            payment_type,
            method_source,
            worker_id,
            policy_no,
            log,
            payment_source_snapshot=payment_source_snapshot,
            cards_on_file=cards_on_file or None,
            stop_event=stop_event,
        )
        if skip_msg:
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
            if skip_msg.startswith("Skipped:"):
                return finish(skip_msg, available_methods=on_file)
            return finish(skip_msg)

        if not submitted:
            try:
                driver.switch_to.default_content()
            except Exception:
                pass
            return finish("Error: could not submit payment form")

        try:
            driver.switch_to.default_content()
        except Exception:
            pass

        # Authorize was clicked - from here a wind-down never drops the row (see the docstring).
        try:
            raw_status = _poll_authorization_result(
                driver,
                wait,
                old_data,
                was_available_,
                amount,
                worker_id,
                log,
                _UserStopOnly(user_stopped),
                heartbeat=heartbeat,
            )
        except StopRequested:
            log.warning(
                "[Worker %s] Quote %s: Stop pressed after Authorize was clicked - recording it as Not Confirmed",
                worker_id,
                quote_id,
            )
            return finish(AUTHORIZE_RESULT_UNREAD)
        return _finalize_auth_result(raw_status, edited=edited)

    except StopRequested:
        raise
    except BrowserSessionLost:
        raise
    except TimeoutException as exc:
        msg = short_error(exc)
        if "Payments tab" in msg:
            return _retryable(finish(f"Error: {msg}"))
        return _retryable(finish(f"Error: TimeoutException: Message: {msg}"))
    except WebDriverException as exc:
        if not is_driver_alive(driver):
            raise BrowserSessionLost(str(exc)) from exc
        return _retryable(finish(f"Error: {short_error(exc)}"))
    except Exception as exc:
        return finish(f"Error: {short_error(exc)}")
    finally:
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        if payment_source_snapshot is not None and quote_id:
            _restore_ok, restore_msg = False, ""
            for _attempt in (1, 2):   # 2026-12-04: retry once (12/04 <QUOTE_ID> failed once while PrivateCompany1 was timing out)
                try:
                    _restore_ok, restore_msg = restore_finance_payment_method(
                        driver,
                        quote_id,
                        payment_source_snapshot,
                        stop_event=stop_event,
                    )
                except Exception as exc:
                    _restore_ok, restore_msg = False, f"Payment Source restore error: {short_error(exc)}"
                log.info(
                    "[Worker %s] Payment Source restore (try %s): %s",
                    worker_id,
                    _attempt,
                    restore_msg,
                )
                if _restore_ok:
                    break
                try:
                    short_pause(3.0)
                except Exception:
                    pass
            if not _restore_ok:
                note = (f"Payment Source NOT restored - was {payment_source_snapshot.get('text') or payment_source_snapshot.get('value')}"
                        f" ({restore_msg}) - check and fix by hand")
                log.error("[Worker %s] Quote %s: %s", worker_id, quote_id, note)
                row = _last_row.get("row")
                if isinstance(row, dict):
                    row["message"] = f"{(row.get('message') or '').strip()} | {note}".strip(" |")
                    row["payment_source_restore"] = "FAILED"

