"""Core PrivateCompany2 payment automation logic."""

from __future__ import annotations

import csv
import logging
import os
import re
import sys
import time
from configparser import ConfigParser
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from command_center.hub_bot_paths import app_base_dir, default_config_path
from command_center.privatecompany2_stores import apply_dealer_slug, parse_csv_row_dealer

BASE_DIR = app_base_dir(__file__)
SIGN_IN_URL = "https://www.privatecompany2.example.com/users/sign_in"
DEALER_SLUG = "<dealer-store-2>"
DEFAULT_INPUT_CSV = BASE_DIR / "payments.csv"
DEFAULT_CONFIG = default_config_path(__file__)
DEFAULT_RESULTS = BASE_DIR / "payment_results.csv"

ELEMENT_WAIT_SECONDS = 30
PAGE_LOAD_WAIT_SECONDS = 20
NAVIGATE_MAX_ATTEMPTS = 3
FLASH_MESSAGE_WAIT_SECONDS = 45
POST_PAYMENT_PAUSE_SECONDS = 1
# Private value (a cap limited price); production reads the real number from private config. 0 in this public copy fails closed: 
# every amount counts as an escalation, so it is skipped and reported, never charged.
ESCALATION_AMOUNT_LIMIT = 0.0
# 2026-11-28 (v2.0.17, Owner approved): same fix as PrivateCompany2 Loan Mod 11/25. Headless Chrome ignores
# --start-maximized and ran at 784x441, so the Confirm payment box (and its submit button) sat
# partly below the viewport. Give headless workers a real 1920x1080 window.
HEADLESS_WINDOW_SIZE = (1920, 1080)
# Pause after the Confirm payment box is fully open, before clicking its submit button.
CONFIRM_MODAL_SETTLE_SECONDS = 0.5
CONFIRM_MODAL_ID = "modal-cancel-scheduled-payment"
PAYMENT_HISTORY_TABLE_SELECTOR = "fieldset.payment-history table.transaction-table"
PAYMENT_ATTEMPT_PANEL_SELECTORS = (
    "#payment-history",
    "fieldset.payment-history",
    "#scheduled-payments_tab",
    "#scheduled-payments",
)
SCHEDULED_PAYMENTS_TAB_SELECTORS = (
    (By.CSS_SELECTOR, 'a[href="#scheduled-payments_tab"]'),
    (By.CSS_SELECTOR, '#loan-details-tabs a[href*="scheduled-payments"]'),
    (By.PARTIAL_LINK_TEXT, "Scheduled Payments"),
)
SCHEDULED_PAYMENTS_AMOUNT_ID = "saved_payment_method_payment_form_amount"
PRE_SUBMIT_BUTTON_ID = "pre-submit"
FORM_OF_PAYMENT_TYPE_ID = "form_of_payment_type"
BANK_TRANSFER_SKIP_MESSAGE = "Bank Transfer, Payment not taken"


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


class TakePaymentUnavailableError(Exception):
    """Scheduled Payments / take-payment UI is absent on this loan page."""

STATUS_LABELS = {
    "success": "Captured",
    "declined": "Declined",
    "expired_card": "Expired Card",
    "insufficient_funds": "Insufficient Funds",
    "invalid_card": "Invalid Card",
    "escalation_account": "Escalation Account",
    "already_paid": "Already Paid",
    "already_attempted": "Already Attempted",
    "error": "Error",
    "other": "Other",
    "pending": "Pending",
    # 2026-11-09: not charged on purpose - a person must look in PrivateCompany2 first
    # (today's history row unreadable, or PrivateCompany2 gave no answer after submit was clicked).
    "needs_review": "Needs Review",
    # 2026-11-10 (Owner): PrivateCompany2 would not open the loan's page after every retry (loan <LOAN_ID>, 11/07-11/10).
    # Never charged (the page check comes first). Its own label so it is counted and never vanishes.
    "error_opening_page": "Error Opening Page",
}

NEEDS_REVIEW_STATUS = "needs_review"
ERROR_OPENING_PAGE_STATUS = "error_opening_page"
# loan_id -> (payment rows, attempt rows) seen by the last pre-charge scan in this worker
LAST_SCAN_COUNTS: dict[str, tuple[int, int]] = {}
# 2026-11-11 (Owner): after a no-answer Submit, wait this long then re-read THIS loan's history
# in the same worker. Configurable via [rules] no_answer_recheck_wait_seconds or env
# NO_ANSWER_RECHECK_WAIT_SECONDS. Was 180s for the old end-of-list re-check.
NO_ANSWER_RECHECK_WAIT_SECONDS = 30
NO_ANSWER_SECOND_READ_WAIT_SECONDS = 15
NO_ANSWER_RATE_ALERT_AFTER = 100
NO_ANSWER_RATE_ALERT_THRESHOLD = 0.10
NO_ANSWER_RATE_ALERT_TAG = "NO_ANSWER_RATE_ALERT"
NO_ANSWER_EVIDENCE_DIRNAME = "no_answer_evidence"
CURRENT_RUNS_DIR: Path | None = None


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
    parser = ConfigParser()
    parser.read(path, encoding="utf-8")
    username = parser.get("login", "username", fallback="").strip()
    password = parser.get("login", "password", fallback="").strip()
    if not username or not password:
        raise ValueError("config must include [login] username and password")
    return username, password


def load_escalation_limit(config_path: Path | None = None) -> float:
    path = resolve_config_path(config_path)
    parser = ConfigParser()
    parser.read(path, encoding="utf-8")
    return parser.getfloat("rules", "escalation_limit", fallback=ESCALATION_AMOUNT_LIMIT)


def set_runs_dir(path: Path | str | None) -> None:
    """Workers call this so a no-answer snapshot lands in the run folder."""
    global CURRENT_RUNS_DIR
    CURRENT_RUNS_DIR = Path(path) if path else None


def load_no_answer_recheck_wait_seconds(config_path: Path | None = None) -> float:
    """Seconds to wait after a no-answer Submit before re-reading this loan (default 30)."""
    env = (os.environ.get("NO_ANSWER_RECHECK_WAIT_SECONDS") or "").strip()
    if env:
        try:
            val = float(env)
            if val >= 0:
                return val
        except ValueError:
            pass
    try:
        path = resolve_config_path(config_path)
        parser = ConfigParser()
        parser.read(path, encoding="utf-8")
        val = parser.getfloat(
            "rules", "no_answer_recheck_wait_seconds", fallback=NO_ANSWER_RECHECK_WAIT_SECONDS
        )
        if val >= 0:
            return val
    except Exception:
        pass
    return float(NO_ANSWER_RECHECK_WAIT_SECONDS)


def load_no_answer_waits(config_path: Path | None = None) -> tuple[float, float]:
    """(first wait, second read wait) from config/env, defaults 30 and 15."""
    first = load_no_answer_recheck_wait_seconds(config_path)
    second = float(NO_ANSWER_SECOND_READ_WAIT_SECONDS)
    env = (os.environ.get("NO_ANSWER_SECOND_READ_WAIT_SECONDS") or "").strip()
    if env:
        try:
            val = float(env)
            if val >= 0:
                second = val
                return (first, second)
        except ValueError:
            pass
    try:
        path = resolve_config_path(config_path)
        parser = ConfigParser()
        parser.read(path, encoding="utf-8")
        val = parser.getfloat(
            "rules", "no_answer_second_read_wait_seconds",
            fallback=NO_ANSWER_SECOND_READ_WAIT_SECONDS,
        )
        if val >= 0:
            second = val
    except Exception:
        pass
    return (first, second)


def parse_amount(amount: str) -> float:
    return float(str(amount).replace(",", "").replace("$", "").strip())


def is_escalation_amount(amount: str, limit: float = ESCALATION_AMOUNT_LIMIT) -> bool:
    return parse_amount(amount) > limit


def _dealer_column_key(normalized: dict[str, str]) -> str | None:
    for alias in ("dealer", "store", "privatecompany2 dealer", "privatecompany2 store"):
        key = normalized.get(alias)
        if key:
            return key
    return None


COLLECTION_DEALER_ALLOWED = ("2", "3")


def read_payments(csv_path: Path) -> list[dict[str, str]]:
    if not csv_path.exists():
        raise FileNotFoundError(f"Input CSV not found: {csv_path}")

    rows: list[dict[str, str]] = []
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV file has no header row")

        normalized = {name.strip().lower(): name for name in reader.fieldnames}
        loan_key = normalized.get("loan id")
        amount_key = normalized.get("amount")
        dealer_key = _dealer_column_key(normalized)
        if not loan_key or not amount_key or not dealer_key:
            raise ValueError("CSV must contain columns: Loan Id, Amount, Dealer")

        for index, row in enumerate(reader, start=2):
            loan_id = (row.get(loan_key) or "").strip()
            amount = (row.get(amount_key) or "").strip()
            dealer_raw = row.get(dealer_key)
            if not loan_id and not amount and not str(dealer_raw or "").strip():
                continue
            if not loan_id or not amount:
                raise ValueError(f"Row {index}: both Loan Id and Amount are required")
            dealer_fields = parse_csv_row_dealer(
                dealer_raw,
                allowed=COLLECTION_DEALER_ALLOWED,
                row_index=index,
            )
            rows.append(
                {
                    "loan_id": loan_id,
                    "amount": amount,
                    **dealer_fields,
                }
            )

    if not rows:
        raise ValueError("No payment rows found in CSV")
    return rows


CSV_TEMPLATE_HEADERS = ("Loan Id", "Amount", "Dealer")
CSV_TEMPLATE_SAMPLE_ROW = ("<LOAN_ID>", "<AMOUNT>", "Store 2")


def generate_template_csv(output_path: Path) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_TEMPLATE_HEADERS)
        writer.writerow(CSV_TEMPLATE_SAMPLE_ROW)
    return output_path


def split_into_chunks(items: list, worker_count: int) -> list[list]:
    count = max(1, min(worker_count, len(items)))
    chunk_size, remainder = divmod(len(items), count)
    chunks: list[list] = []
    start = 0
    for index in range(count):
        size = chunk_size + (1 if index < remainder else 0)
        chunks.append(items[start : start + size])
        start += size
    return chunks


# Observed PrivateCompany2 flash messages from production runs.
KNOWN_OUTCOMES = {
    "success": "Thank You! Your Payment was Successful",
    "insufficient_funds": (
        "We are sorry we are unable to accept this payment at this time, "
        "Your bank is reporting insufficient funds for this account. "
        "Please add funds and try again"
    ),
    "declined": (
        "Your payment was declined by the card issuing bank. "
        "Please use a different payment method."
    ),
}


def classify_payment_result(message: str) -> str:
    lowered = (message or "").lower().strip()
    if not lowered:
        return "other"

    # Known PrivateCompany2 responses (checked first for accuracy).
    if "payment was successful" in lowered or (
        "thank you" in lowered and "successful" in lowered
    ):
        return "success"
    if "insufficient funds" in lowered or "unable to accept this payment" in lowered:
        return "insufficient_funds"
    if "declined by the card issuing bank" in lowered or (
        "declined" in lowered and "payment method" in lowered
    ):
        return "declined"

    # Additional patterns seen on similar payment portals.
    if any(token in lowered for token in ("expired", "expiration", "exp date", "card has expired")):
        return "expired_card"
    if any(token in lowered for token in ("invalid card", "card number", "invalid account")):
        return "invalid_card"
    if "declined" in lowered:
        return "declined"
    if "insufficient" in lowered:
        return "insufficient_funds"
    if "timed out" in lowered or "browser error" in lowered:
        return "error"
    if any(
        token in lowered
        for token in ("success", "thank you", "processed", "approved", "payment received", "has been made")
    ):
        return "success"
    if "error" in lowered or "failed" in lowered:
        return "error"
    return "other"


def create_driver(headless: bool = False) -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    options.add_argument("--disable-notifications")
    options.add_argument("--disable-blink-features=AutomationControlled")
    if headless:
        options.add_argument("--headless=new")
        # 2026-11-28 (v2.0.17): full-size window, like PrivateCompany2 Loan Mod (see HEADLESS_WINDOW_SIZE).
        options.add_argument(f"--window-size={HEADLESS_WINDOW_SIZE[0]},{HEADLESS_WINDOW_SIZE[1]}")

    try:
        driver = bind_safe_quit(webdriver.Chrome(options=options))
    except WebDriverException:
        from pathlib import Path as _Path

        wdm_root = _Path.home() / ".wdm" / "drivers" / "chromedriver" / "win64"
        candidates = sorted(wdm_root.rglob("chromedriver.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not candidates:
            raise
        driver = bind_safe_quit(webdriver.Chrome(service=Service(str(candidates[0])), options=options))

    if headless:
        try:
            driver.set_window_size(*HEADLESS_WINDOW_SIZE)
        except Exception:  # the command-line size above already applies
            pass
    driver.implicitly_wait(2)
    return driver


def wait_for(driver: webdriver.Chrome, seconds: int = ELEMENT_WAIT_SECONDS) -> WebDriverWait:
    return WebDriverWait(driver, seconds)


def step_delay(seconds: float, driver=None, kind: str = "ui", stop_event=None) -> None:
    try:
        from command_center.selenium_pause import step_delay as hub_step_delay

        hub_step_delay(seconds, driver, kind=kind, stop_event=stop_event)
    except ImportError:
        if seconds > 0:
            time.sleep(seconds)


@contextmanager
def fast_dom_scan(driver: webdriver.Chrome):
    """Scan helpers with implicit wait 0 so missing elements fail instantly."""
    driver.implicitly_wait(0)
    try:
        yield
    finally:
        driver.implicitly_wait(2)


# Per-browser attempt rows from the history gate — reused on Scheduled Payments tab.
_LOAN_SCAN_CACHE: dict[int, dict[str, object]] = {}


def _set_loan_scan_cache(
    driver: webdriver.Chrome, loan_id: str, attempt_rows: list[dict[str, str]]
) -> None:
    _LOAN_SCAN_CACHE[id(driver)] = {
        "loan_id": loan_id,
        "attempt_rows": list(attempt_rows),
    }


def _get_loan_scan_cache(
    driver: webdriver.Chrome, loan_id: str
) -> list[dict[str, str]] | None:
    entry = _LOAN_SCAN_CACHE.get(id(driver))
    if not entry or entry.get("loan_id") != loan_id:
        return None
    rows = entry.get("attempt_rows")
    return list(rows) if isinstance(rows, list) else None


def _clear_loan_scan_cache(driver: webdriver.Chrome) -> None:
    _LOAN_SCAN_CACHE.pop(id(driver), None)


def _wait_for_document_ready(
    driver: webdriver.Chrome, timeout: int = PAGE_LOAD_WAIT_SECONDS
) -> None:
    WebDriverWait(driver, timeout).until(
        lambda d: d.execute_script("return document.readyState") == "complete"
    )


def _click_element(driver: webdriver.Chrome, element) -> None:
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    step_delay(0.25)
    driver.execute_script("arguments[0].click();", element)


def _payment_history_panel_visible(driver: webdriver.Chrome) -> bool:
    try:
        table = driver.find_element(By.CSS_SELECTOR, PAYMENT_HISTORY_TABLE_SELECTOR)
        return table.is_displayed()
    except WebDriverException:
        return False


def _scheduled_payments_amount_visible(driver: webdriver.Chrome) -> bool:
    try:
        field = driver.find_element(By.ID, SCHEDULED_PAYMENTS_AMOUNT_ID)
        return field.is_displayed() and field.is_enabled()
    except WebDriverException:
        return False


def _find_scheduled_payments_tab_link(driver: webdriver.Chrome):
    for by, selector in SCHEDULED_PAYMENTS_TAB_SELECTORS:
        for link in driver.find_elements(by, selector):
            try:
                return link
            except WebDriverException:
                continue
    return None


def _saved_payment_method_label(driver: webdriver.Chrome) -> str:
    """Selected value on PrivateCompany2 Scheduled Payments form_of_payment_type dropdown."""
    try:
        select_el = driver.find_element(By.ID, FORM_OF_PAYMENT_TYPE_ID)
        option = select_el.find_element(By.CSS_SELECTOR, "option:checked")
        return (option.text or option.get_attribute("value") or "").strip()
    except WebDriverException:
        return ""


def _is_bank_transfer_payment_method(driver: webdriver.Chrome) -> bool:
    """True when Scheduled Payments shows ACH/bank transfer instead of card charge UI."""
    if _scheduled_payments_amount_visible(driver):
        return False
    label = _saved_payment_method_label(driver).lower()
    if label:
        return "bank transfer" in label or label == "ach"
    for selector in ("#scheduled-payments_tab", "#scheduled-payments", "#existing-payment-method-options"):
        try:
            panel = driver.find_element(By.CSS_SELECTOR, selector)
            text = (panel.text or "").lower()
            if "bank transfer" in text:
                return True
        except WebDriverException:
            continue
    return False


def _raise_if_bank_transfer_blocks_take_payment(
    driver: webdriver.Chrome,
    loan_id: str,
) -> None:
    if not _is_bank_transfer_payment_method(driver):
        return
    raise TakePaymentUnavailableError(BANK_TRANSFER_SKIP_MESSAGE)


def is_transient_collection_error(message: str) -> bool:
    """True for mechanical timeouts/load errors that should be retried."""
    msg = (message or "").lower()
    if not msg:
        return False
    if "take payment not available" in msg:
        return False
    if "bank transfer, payment not taken" in msg:
        return False
    if "payment history navigate" in msg and "failed after" in msg:
        return True
    if "timed out waiting for page element" in msg:
        return True
    if "activate scheduled payments" in msg:
        return True
    if msg.startswith("browser error:"):
        return True
    return False


def is_take_payment_unavailable(driver: webdriver.Chrome) -> bool:
    """True when the loan page has no card take-payment path after a full load."""
    if _scheduled_payments_amount_visible(driver):
        return False
    if _is_bank_transfer_payment_method(driver):
        return True
    try:
        driver.find_element(By.ID, PRE_SUBMIT_BUTTON_ID)
        return False
    except WebDriverException:
        pass
    return True


def _activate_scheduled_payments_via_js(driver: webdriver.Chrome) -> bool:
    """Last-resort: click tab link or set hash for Foundation tabs."""
    return bool(
        driver.execute_script(
            """
            const selectors = [
                'a[href="#scheduled-payments_tab"]',
                '#loan-details-tabs a[href*="scheduled-payments"]',
            ];
            for (const sel of selectors) {
                const link = document.querySelector(sel);
                if (link) {
                    link.click();
                    return true;
                }
            }
            if (window.location.hash !== '#scheduled-payments_tab') {
                window.location.hash = 'scheduled-payments_tab';
            }
            return false;
            """
        )
    )


def login(driver: webdriver.Chrome, username: str, password: str, delay_seconds: float = 0) -> None:
    driver.get(SIGN_IN_URL)
    step_delay(delay_seconds)
    wait = wait_for(driver)
    email_input = wait.until(EC.presence_of_element_located((By.ID, "user_email")))
    password_input = driver.find_element(By.ID, "user_password")
    email_input.clear()
    email_input.send_keys(username)
    step_delay(delay_seconds)
    password_input.clear()
    password_input.send_keys(password)
    step_delay(delay_seconds)
    driver.find_element(By.CSS_SELECTOR, "form#new_user input[type='submit']").click()
    wait.until(lambda d: "/users/sign_in" not in d.current_url)
    step_delay(delay_seconds)
    _dismiss_dealer_prompt_if_present(driver)
    step_delay(delay_seconds)


def _dismiss_dealer_prompt_if_present(driver: webdriver.Chrome) -> None:
    for link in driver.find_elements(By.PARTIAL_LINK_TEXT, "DEALER"):
        try:
            if link.is_displayed():
                link.click()
                time.sleep(1)
                return
        except WebDriverException:
            pass


def loan_url(loan_id: str) -> str:
    return (
        f"https://www.privatecompany2.example.com/dealers/{DEALER_SLUG}/loans/{loan_id}"
        "#scheduled-payments_tab"
    )


def loan_page_url(loan_id: str) -> str:
    """Loan page URL with no #part - driver.get() of it always does a real page load (GET)."""
    return f"https://www.privatecompany2.example.com/dealers/{DEALER_SLUG}/loans/{loan_id}"


def _same_document(current_url: str, target_url: str) -> bool:
    """True when only the #part differs - Chrome would NOT reload the page for driver.get()."""
    cur = (current_url or "").split("#", 1)[0].rstrip("/")
    tgt = (target_url or "").split("#", 1)[0].rstrip("/")
    return bool(cur) and cur == tgt


def reload_loan_page(driver: webdriver.Chrome, loan_id: str) -> None:
    """Real reload of this loan's page (2026-11-28, v2.0.17).

    Closes any open PrivateCompany2 box first, then loads the URL with no #part, which is a fresh GET
    (never driver.refresh(), which could re-send a POST). Clears a leftover Confirm payment
    box and its dark background (div.reveal-modal-bg) so nothing covers the page.
    """
    try:
        close_visible_modals(driver)
    except Exception:  # noqa: BLE001 - the reload below clears it anyway
        pass
    driver.get(loan_page_url(loan_id))
    _wait_for_document_ready(driver)


def payment_history_url(loan_id: str) -> str:
    return (
        f"https://www.privatecompany2.example.com/dealers/{DEALER_SLUG}/loans/{loan_id}"
        "#payment-history"
    )


def open_payment_history_tab(
    driver: webdriver.Chrome, timeout: int = 20, delay_seconds: float = 0
) -> None:
    """Click Payment History tab and wait for the transaction table."""
    wait = wait_for(driver, timeout)
    _wait_for_document_ready(driver, min(timeout, PAGE_LOAD_WAIT_SECONDS))
    wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "#loan-details-tabs")))

    if not _payment_history_panel_visible(driver):
        tab_link = wait.until(
            EC.presence_of_element_located((By.CSS_SELECTOR, 'a[href="#payment-history"]'))
        )
        _click_element(driver, tab_link)

    wait.until(
        EC.visibility_of_element_located((By.CSS_SELECTOR, PAYMENT_HISTORY_TABLE_SELECTOR))
    )
    step_delay(delay_seconds)


def open_scheduled_payments_tab(
    driver: webdriver.Chrome,
    timeout: int = ELEMENT_WAIT_SECONDS,
    delay_seconds: float = 0,
    logger: logging.Logger | None = None,
    loan_id: str = "",
) -> None:
    """Activate Scheduled Payments tab and wait for the amount field."""
    log = logger or logging.getLogger(__name__)
    wait = wait_for(driver, timeout)
    _wait_for_document_ready(driver, min(timeout, PAGE_LOAD_WAIT_SECONDS))
    wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "#loan-details-tabs")))

    if not _scheduled_payments_amount_visible(driver):
        tab_link = _find_scheduled_payments_tab_link(driver)
        if tab_link is not None:
            log.info("Clicking Scheduled Payments tab link")
            _click_element(driver, tab_link)
        else:
            log.info("Scheduled Payments tab link not found; trying JS activation")
            _activate_scheduled_payments_via_js(driver)
        step_delay(delay_seconds if delay_seconds > 0 else 0.5)

    _raise_if_bank_transfer_blocks_take_payment(driver, loan_id)

    wait.until(
        EC.element_to_be_clickable((By.ID, SCHEDULED_PAYMENTS_AMOUNT_ID))
    )
    step_delay(delay_seconds)


def activate_scheduled_payments_for_take_payment(
    driver: webdriver.Chrome,
    loan_id: str,
    delay_seconds: float = 0,
    max_attempts: int = NAVIGATE_MAX_ATTEMPTS,
    logger: logging.Logger | None = None,
) -> None:
    """
    Open Scheduled Payments after Payment History scan.

    First tries tab click on the current loan page (Loan Mod pattern). Falls back
    to full page load when the in-page tab switch does not expose the amount field.
    """
    log = logger or logging.getLogger(__name__)
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        use_full_navigation = attempt > 1
        try:
            if use_full_navigation:
                log.info(
                    "Loan %s — Scheduled Payments attempt %s/%s (full page load)",
                    loan_id,
                    attempt,
                    max_attempts,
                )
                driver.get(loan_url(loan_id))
                _wait_for_document_ready(driver)
                WebDriverWait(driver, PAGE_LOAD_WAIT_SECONDS).until(
                    lambda d, lid=loan_id: f"/loans/{lid}" in (d.current_url or "")
                )
                step_delay(delay_seconds if delay_seconds > 0 else 2.0)
            else:
                log.info(
                    "Loan %s — Scheduled Payments attempt %s/%s (tab click from Payment History)",
                    loan_id,
                    attempt,
                    max_attempts,
                )

            open_scheduled_payments_tab(
                driver,
                delay_seconds=delay_seconds,
                logger=log,
                loan_id=loan_id,
            )
            log.info("Loan %s — Scheduled Payments tab ready", loan_id)
            return
        except TakePaymentUnavailableError:
            raise
        except (TimeoutException, WebDriverException) as exc:
            last_exc = exc
            log.warning(
                "Scheduled Payments activate loan %s attempt %s/%s failed: %s",
                loan_id,
                attempt,
                max_attempts,
                exc,
            )
            step_delay(delay_seconds if delay_seconds > 0 else 1.0)
    try:
        driver.get(loan_url(loan_id))
        _wait_for_document_ready(driver)
        if is_take_payment_unavailable(driver):
            if _is_bank_transfer_payment_method(driver):
                raise TakePaymentUnavailableError(BANK_TRANSFER_SKIP_MESSAGE)
            raise TakePaymentUnavailableError("Take payment not available on this loan")
    except TakePaymentUnavailableError:
        raise
    except Exception:
        pass
    raise TimeoutException(
        f"Activate Scheduled Payments for loan {loan_id} failed after "
        f"{max_attempts} attempts: {last_exc}"
    ) from last_exc


def navigate_to_payment_history(
    driver: webdriver.Chrome,
    loan_id: str,
    delay_seconds: float = 0,
    max_attempts: int = NAVIGATE_MAX_ATTEMPTS,
    logger: logging.Logger | None = None,
) -> None:
    """Open loan Payment History tab with retries (PrivateCompany2 AJAX tabs)."""
    log = logger or logging.getLogger(__name__)
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            # 2026-11-28 (v2.0.17): on the same loan (no-answer re-check, retry) a #-only change
            # does not reload, so the old page (and an open Confirm box) stayed. Reload for real.
            try:
                current = driver.current_url or ""
            except Exception:  # noqa: BLE001
                current = ""
            if _same_document(current, payment_history_url(loan_id)):
                log.info("Loan %s — reloading the loan page (already on it) for a fresh read", loan_id)
                reload_loan_page(driver, loan_id)
            driver.get(payment_history_url(loan_id))
            _wait_for_document_ready(driver)
            WebDriverWait(driver, PAGE_LOAD_WAIT_SECONDS).until(
                lambda d, lid=loan_id: f"/loans/{lid}" in (d.current_url or "")
            )
            open_payment_history_tab(driver, delay_seconds=delay_seconds)
            return
        except (TimeoutException, WebDriverException) as exc:
            last_exc = exc
            log.warning(
                "Payment History navigate loan %s attempt %s/%s failed: %s",
                loan_id,
                attempt,
                max_attempts,
                exc,
            )
            step_delay(delay_seconds if delay_seconds > 0 else 1.0)
    raise TimeoutException(
        f"Navigate to Payment History for loan {loan_id} failed after "
        f"{max_attempts} attempts: {last_exc}"
    ) from last_exc


def _today_payment_history_date_prefixes() -> set[str]:
    """Calendar-day prefixes for Payment History dates (Aug 10, 2026 at ...)."""
    now = datetime.now()
    prefixes = {
        now.strftime("%b %d, %Y"),
        now.strftime("%B %d, %Y"),
    }
    try:
        if sys.platform == "win32":
            prefixes.add(now.strftime("%b %#d, %Y"))
            prefixes.add(now.strftime("%B %#d, %Y"))
        else:
            prefixes.add(now.strftime("%b %-d, %Y"))
            prefixes.add(now.strftime("%B %-d, %Y"))
    except ValueError:
        pass
    for prefix in list(prefixes):
        parts = prefix.split(" ", 1)
        if len(parts) == 2 and len(parts[1]) >= 2 and parts[1][0] == "0":
            prefixes.add(f"{parts[0]} {parts[1][1:]}")
    return {p for p in prefixes if p}


def _payment_history_date_matches_today(cell_text: str) -> bool:
    text = (cell_text or "").strip()
    if not text:
        return False
    date_part = text.split(" at ", 1)[0].strip()
    prefixes = _today_payment_history_date_prefixes()
    return any(date_part.startswith(prefix) or date_part == prefix for prefix in prefixes)


def _today_payment_attempt_date_prefixes() -> set[str]:
    """MM/DD/YY prefixes for nested payment attempt rows (08/11/26 09:37 EDT)."""
    now = datetime.now()
    prefixes = {now.strftime("%m/%d/%y")}
    try:
        if sys.platform == "win32":
            prefixes.add(now.strftime("%#m/%#d/%y"))
        else:
            prefixes.add(now.strftime("%-m/%-d/%y"))
    except ValueError:
        pass
    for prefix in list(prefixes):
        parts = prefix.split("/")
        if len(parts) == 3:
            month, day, year = parts
            prefixes.add(f"{month.zfill(2)}/{day.zfill(2)}/{year}")
            prefixes.add(f"{int(month)}/{int(day)}/{year}")
    return {p for p in prefixes if p}


def _payment_attempt_date_matches_today(cell_text: str) -> bool:
    text = (cell_text or "").strip()
    if not text:
        return False
    date_part = text.split()[0].strip()
    prefixes = _today_payment_attempt_date_prefixes()
    return any(date_part.startswith(prefix) or date_part == prefix for prefix in prefixes)


def _parse_payment_attempt_datetime(cell_text: str) -> datetime | None:
    text = (cell_text or "").strip()
    if not text:
        return None
    for fmt in ("%m/%d/%y %H:%M %Z", "%m/%d/%y %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    date_part = text.split()[0].strip()
    for fmt in ("%m/%d/%y",):
        try:
            return datetime.strptime(date_part, fmt)
        except ValueError:
            continue
    return None


def _is_payment_attempt_detail_row(class_attr: str, cells) -> bool:
    classes = (class_attr or "").split()
    if "payment-details" in classes or "pending" in classes:
        return True
    if len(cells) >= 3:
        first = (
            cells[0].get_attribute("textContent") or cells[0].text or ""
        ).strip().lower()
        if "transaction failed" in first or "error code" in first:
            return True
        joined = " ".join(
            (cell.get_attribute("textContent") or cell.text or "").strip().lower()
            for cell in cells
        )
        if "profile sale" in joined and re.search(r"\d{1,2}/\d{1,2}/\d{2}", joined):
            return True
    return False


def _looks_like_short_attempt_date(text: str) -> bool:
    return bool(re.search(r"\b\d{1,2}/\d{1,2}/\d{2}\b", (text or "").strip()))


def _extract_short_attempt_date(cells_text: list[str]) -> str:
    """Attempt rows put the timestamp in the last column (08/11/26 09:37 EDT)."""
    if cells_text:
        last = (cells_text[-1] or "").strip()
        if _looks_like_short_attempt_date(last):
            return last
    for text in reversed(cells_text):
        stripped = (text or "").strip()
        if _looks_like_short_attempt_date(stripped):
            return stripped
    return ""


def _parse_attempt_row_from_cells(cells_text: list[str], class_attr: str = "") -> dict[str, str] | None:
    cleaned = [(text or "").strip() for text in cells_text if (text or "").strip()]
    if len(cleaned) < 3:
        return None

    attempt_date = _extract_short_attempt_date(cleaned)
    if not attempt_date:
        return None

    joined = " ".join(cleaned).lower()
    looks_like_attempt = (
        "payment-details" in class_attr
        or "pending" in class_attr
        or "profile sale" in joined
        or "transaction failed" in joined
        or "error code" in joined
        or "creditcard" in joined
        or "do not honor" in joined
        or "insufficient funds" in joined
    )
    if not looks_like_attempt:
        return None

    description = cleaned[0]
    payment_type = next((text for text in cleaned if "profile sale" in text.lower()), "")
    payment_method = next(
        (text for text in cleaned if "card" in text.lower() or text.upper() == "CREDITCARD"),
        cleaned[2] if len(cleaned) > 2 else "",
    )
    reference = cleaned[1] if len(cleaned) > 1 else ""

    return {
        "description": description,
        "reference": reference,
        "payment_method": payment_method,
        "type": payment_type or (cleaned[3] if len(cleaned) > 3 else ""),
        "attempt_date": attempt_date,
        "row_class": class_attr,
    }


def _attempt_row_key(row: dict[str, str]) -> tuple[str, ...]:
    return (
        row.get("attempt_date", ""),
        row.get("description", ""),
        row.get("type", ""),
        row.get("reference", ""),
    )


def _expand_payment_history_details(
    driver: webdriver.Chrome,
    logger: logging.Logger | None = None,
    *,
    today_only: bool = True,
) -> None:
    """Expand Payment History rows — today-dated only by default (fast path)."""
    log = logger or logging.getLogger(__name__)
    clicked = 0

    with fast_dom_scan(driver):
        for row in driver.find_elements(
            By.CSS_SELECTOR,
            "fieldset.payment-history table.transaction-table tbody tr",
        ):
            class_attr = (row.get_attribute("class") or "").strip()
            if "payment-details" in class_attr or "pending" in class_attr:
                continue
            cells = row.find_elements(By.TAG_NAME, "td")
            if not cells:
                continue
            if today_only:
                date_text = (
                    cells[0].get_attribute("textContent") or cells[0].text or ""
                ).strip()
                if not _payment_history_date_matches_today(date_text):
                    continue
            try:
                if row.is_displayed():
                    _click_element(driver, cells[0])
                    clicked += 1
                    step_delay(0.1)
            except WebDriverException:
                pass

    if clicked:
        log.info("Expanded %s today Payment History detail row(s)", clicked)
        step_delay(0.25)


def _parse_payment_history_datetime(cell_text: str) -> datetime | None:
    text = (cell_text or "").strip()
    if not text:
        return None
    for fmt in ("%b %d, %Y at %I:%M %p", "%B %d, %Y at %I:%M %p"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    date_part = text.split(" at ", 1)[0].strip()
    for fmt in ("%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(date_part, fmt)
        except ValueError:
            continue
    return None


def _cell_text(cell) -> str:
    """Cell text that does not depend on the row being visible on screen.

    2026-11-09: the date was read via textContent but the other cells via .text,
    which Selenium returns blank for hidden/collapsed rows. A blank status never
    blocked a charge (8 loans charged after PrivateCompany2 autopay that morning).
    """
    raw = cell.get_attribute("textContent") or cell.text or ""
    return " ".join(raw.split())


def _extract_payment_history_rows(driver: webdriver.Chrome) -> list[dict[str, str]]:
    rows = driver.find_elements(
        By.CSS_SELECTOR,
        "fieldset.payment-history table.transaction-table tbody tr",
    )
    parsed: list[dict[str, str]] = []
    for row in rows:
        class_attr = (row.get_attribute("class") or "").strip()
        cells = row.find_elements(By.TAG_NAME, "td")
        if _is_payment_attempt_detail_row(class_attr, cells):
            continue
        if len(cells) < 5:
            continue
        payment_date = _cell_text(cells[0])
        if not payment_date:
            continue
        parsed.append(
            {
                "payment_date": payment_date,
                "amount": _cell_text(cells[1]),
                "payment_method": _cell_text(cells[2]),
                "type": _cell_text(cells[3]),
                "status": _cell_text(cells[4]),
            }
        )
    return parsed


def _parse_pending_row(row) -> dict[str, str] | None:
    class_attr = (row.get_attribute("class") or "").strip()
    cells = row.find_elements(By.TAG_NAME, "td")
    if len(cells) < 3:
        return None
    cells_text = [
        (cell.get_attribute("textContent") or cell.text or "").strip()
        for cell in cells
    ]
    attempt = _parse_attempt_row_from_cells(cells_text, class_attr)
    if attempt is None and len(cells_text) >= 5:
        attempt = {
            "description": cells_text[0],
            "reference": cells_text[1],
            "payment_method": cells_text[2],
            "type": cells_text[3],
            "attempt_date": cells_text[-1],
            "row_class": class_attr or "pending",
        }
    return attempt


def _extract_pending_rows_global(driver: webdriver.Chrome) -> list[dict[str, str]]:
    """Find tr.pending anywhere on the loan page (attempt log is often outside fieldset.payment-history)."""
    parsed: list[dict[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    for row in driver.find_elements(By.CSS_SELECTOR, "tr.pending"):
        attempt = _parse_pending_row(row)
        if not attempt:
            continue
        key = _attempt_row_key(attempt)
        if key in seen:
            continue
        seen.add(key)
        parsed.append(attempt)
    return parsed


def _blocking_attempt_from_page_text(driver: webdriver.Chrome) -> dict[str, str] | None:
    """Fallback when Selenium row selectors miss AJAX-rendered attempt tables."""
    try:
        page_text = driver.find_element(By.TAG_NAME, "body").get_attribute("textContent") or ""
    except WebDriverException:
        return None
    lowered = page_text.lower()
    if "profile sale" not in lowered:
        return None
    if "transaction failed" not in lowered and "error code" not in lowered:
        return None

    for prefix in _today_payment_attempt_date_prefixes():
        if re.search(rf"\b{re.escape(prefix)}\b", page_text):
            snippet = "Transaction failed"
            for line in page_text.splitlines():
                line = line.strip()
                if prefix in line and (
                    "transaction failed" in line.lower() or "profile sale" in line.lower()
                ):
                    snippet = line[:240]
                    break
            return {
                "description": snippet,
                "reference": "",
                "payment_method": "CREDITCARD",
                "type": "Profile Sale",
                "attempt_date": prefix,
                "row_class": "page-text-fallback",
            }
    return None


def _collect_payment_attempt_rows_fast(
    driver: webdriver.Chrome,
    loan_id: str = "",
    logger: logging.Logger | None = None,
) -> list[dict[str, str]]:
    """Tier 1: page text + visible tr.pending only (~1s, not a full DOM crawl)."""
    log = logger or logging.getLogger(__name__)
    fallback = _blocking_attempt_from_page_text(driver)
    if fallback:
        log.info("Loan %s — attempt detected via page text (fast path)", loan_id)
        return [fallback]

    with fast_dom_scan(driver):
        pending = _extract_pending_rows_global(driver)
    if pending:
        log.info(
            "Loan %s — fast scan found %s pending attempt row(s)",
            loan_id,
            len(pending),
        )
    return pending


def _collect_payment_attempt_rows_deep(
    driver: webdriver.Chrome,
    loan_id: str = "",
    logger: logging.Logger | None = None,
) -> list[dict[str, str]]:
    """Tier 2 fallback: panel scans when fast path is inconclusive."""
    log = logger or logging.getLogger(__name__)
    merged: list[dict[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    with fast_dom_scan(driver):
        for batch in (
            _extract_pending_rows_global(driver),
            _extract_payment_attempt_rows(
                driver, panel_selectors=PAYMENT_ATTEMPT_PANEL_SELECTORS
            ),
        ):
            for row in batch:
                key = _attempt_row_key(row)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(row)

    if not merged:
        fallback = _blocking_attempt_from_page_text(driver)
        if fallback:
            merged.append(fallback)
            log.info("Loan %s — attempt detected via page text (deep fallback)", loan_id)
    if merged:
        log.info(
            "Loan %s — deep scan found %s attempt row(s)",
            loan_id,
            len(merged),
        )
    return merged


def _collect_all_payment_attempt_rows(
    driver: webdriver.Chrome,
    loan_id: str = "",
    logger: logging.Logger | None = None,
) -> list[dict[str, str]]:
    """Collect attempt rows — fast path first, deep scan only if needed."""
    rows = _collect_payment_attempt_rows_fast(driver, loan_id=loan_id, logger=logger)
    if rows:
        return rows
    return _collect_payment_attempt_rows_deep(driver, loan_id=loan_id, logger=logger)


def _extract_payment_attempt_rows(
    driver: webdriver.Chrome,
    panel_selectors: tuple[str, ...] | None = None,
) -> list[dict[str, str]]:
    """Collect Profile Sale / failed card attempt rows from Payment History and Scheduled Payments."""
    panels = panel_selectors or PAYMENT_ATTEMPT_PANEL_SELECTORS
    parsed: list[dict[str, str]] = []
    seen: set[tuple[str, ...]] = set()

    for panel in panels:
        row_selectors = (f"{panel} tr.pending", f"{panel} tr")
        seen_elements: set[str] = set()
        for selector in row_selectors:
            for row in driver.find_elements(By.CSS_SELECTOR, selector):
                row_id = row.id
                if row_id and row_id in seen_elements:
                    continue
                if row_id:
                    seen_elements.add(row_id)
                class_attr = (row.get_attribute("class") or "").strip()
                cells = row.find_elements(By.TAG_NAME, "td")
                if len(cells) < 3:
                    continue
                cells_text = [
                    (cell.get_attribute("textContent") or cell.text or "").strip()
                    for cell in cells
                ]
                attempt = _parse_attempt_row_from_cells(cells_text, class_attr)
                if (
                    attempt is None
                    and _is_payment_attempt_detail_row(class_attr, cells)
                    and len(cells_text) >= 5
                ):
                    attempt = {
                        "description": cells_text[0],
                        "reference": cells_text[1],
                        "payment_method": cells_text[2],
                        "type": cells_text[3],
                        "attempt_date": cells_text[-1],
                        "row_class": class_attr,
                    }
                if not attempt:
                    continue
                key = _attempt_row_key(attempt)
                if key in seen:
                    continue
                seen.add(key)
                parsed.append(attempt)
    return parsed


def _row_blocks_collection(row: dict[str, str]) -> bool:
    """True when today's payment in history should block another take-payment."""
    if not _payment_history_date_matches_today(row.get("payment_date", "")):
        return False
    status = (row.get("status") or "").strip().lower()
    if "declined" in status:
        return True
    if "approved" in status:
        return True
    # Same-day Pending (e.g. ACH in flight) — avoid double charge like loan <LOAN_ID> Oct 2026.
    if "pending" in status:
        return True
    # Unchanged (Owner 11/09: nothing chargeable may be skipped by a glitch):
    # a payment refunded / voided / reversed today does not block a new charge.
    if any(word in status for word in ("refund", "void", "revers")):
        return False
    # 2026-11-09: any other payment dated today - blank (unreadable) or a status we have
    # never seen - is never charged over. It goes to Needs Review instead.
    return True


def _payment_history_block_type(row: dict[str, str]) -> str:
    status = (row.get("status") or "").strip().lower()
    if not status:
        return NEEDS_REVIEW_STATUS
    if "declined" in status:
        return "already_attempted"
    if "approved" in status or "pending" in status:
        return "already_paid"
    return NEEDS_REVIEW_STATUS


def _today_history_rows_summary(rows: list[dict[str, str]], limit: int = 5) -> str:
    """Today's Payment History rows for the log (date, type, status, amount - no card digits)."""
    today_rows = [
        row for row in rows if _payment_history_date_matches_today(row.get("payment_date", ""))
    ]
    if not today_rows:
        return "none dated today"
    parts = [
        f"{row.get('payment_date', '')} | {row.get('type', '')} | "
        f"status={row.get('status', '') or '(blank)'} | {row.get('amount', '')}"
        for row in today_rows[:limit]
    ]
    more = f" (+{len(today_rows) - limit} more)" if len(today_rows) > limit else ""
    return "; ".join(parts) + more


def _log_nonblocking_attempt_rows(
    loan_id: str,
    attempt_rows: list[dict[str, str]],
    logger: logging.Logger,
    *,
    limit: int = 3,
) -> None:
    """Explain why visible pending attempts did not block (usually not today's date)."""
    if not attempt_rows:
        return
    blocking = find_blocking_payment_attempt_today(attempt_rows)
    if blocking:
        return
    for attempt in attempt_rows[:limit]:
        logger.info(
            "Loan %s — pending attempt row not blocking today: date=%s type=%s desc=%s",
            loan_id,
            (attempt.get("attempt_date") or attempt.get("payment_date") or "").strip(),
            (attempt.get("type") or "").strip(),
            (attempt.get("description") or "")[:120],
        )
    if len(attempt_rows) > limit:
        logger.info(
            "Loan %s — %s more attempt row(s) omitted from debug log",
            loan_id,
            len(attempt_rows) - limit,
        )


def _row_blocks_collection_attempt(row: dict[str, str]) -> bool:
    """True when a same-day attempt (card or ACH in flight) should block take-payment."""
    if not _payment_attempt_date_matches_today(row.get("attempt_date", "")):
        return False
    row_class = (row.get("row_class") or "").lower()
    if "pending" in row_class:
        return True
    joined = " ".join(
        [
            row.get("description", ""),
            row.get("type", ""),
            row.get("payment_method", ""),
            row_class,
        ]
    ).lower()
    if "bank transfer" in joined or " ach" in joined or joined.startswith("ach"):
        return True
    if "profile sale" in joined:
        return True
    if "transaction failed" in joined or "error code" in joined:
        return True
    return "creditcard" in joined or "debit card" in joined


def find_blocking_payment_today(rows: list[dict[str, str]]) -> dict[str, str] | None:
    blocking = [row for row in rows if _row_blocks_collection(row)]
    if not blocking:
        return None
    blocking.sort(
        key=lambda row: _parse_payment_history_datetime(row["payment_date"]) or datetime.max
    )
    return blocking[0]


def find_blocking_payment_attempt_today(
    attempt_rows: list[dict[str, str]],
) -> dict[str, str] | None:
    blocking = [row for row in attempt_rows if _row_blocks_collection_attempt(row)]
    if not blocking:
        return None
    blocking.sort(
        key=lambda row: _parse_payment_attempt_datetime(row["attempt_date"]) or datetime.max
    )
    return blocking[0]


def find_blocking_payment_history(
    rows: list[dict[str, str]],
    attempt_rows: list[dict[str, str]],
) -> dict[str, object] | None:
    paid = find_blocking_payment_today(rows)
    if paid:
        return {"block_type": _payment_history_block_type(paid), "row": paid}
    attempted = find_blocking_payment_attempt_today(attempt_rows)
    if attempted:
        return {"block_type": "already_attempted", "row": attempted}
    return None


def _format_already_paid_message(row: dict[str, str]) -> str:
    return (
        f"{row.get('payment_method', '')} · "
        f"{row.get('payment_date', '')} · "
        f"{row.get('type', '')} · "
        f"{row.get('status', '')} · "
        f"{row.get('amount', '')}"
    )


def _format_already_attempted_message(row: dict[str, str]) -> str:
    if row.get("attempt_date") or row.get("description"):
        return (
            "Transaction already attempted today · "
            f"{row.get('type', '')} · "
            f"{row.get('attempt_date', '')} · "
            f"{row.get('description', '')}"
        )
    return (
        "Transaction already attempted today · "
        f"{row.get('type', '')} · "
        f"{row.get('payment_date', '')} · "
        f"{row.get('status', '')} · "
        f"{row.get('amount', '')}"
    )


def scan_payment_history_before_take_payment(
    driver: webdriver.Chrome,
    loan_id: str,
    logger: logging.Logger | None = None,
    delay_seconds: float = 0,
) -> dict[str, object] | None:
    """Return blocking Payment History result, or None if take-payment may proceed."""
    log = logger or logging.getLogger(__name__)
    started = time.monotonic()
    log.info("Checking payment history for loan %s before take-payment", loan_id)
    navigate_to_payment_history(
        driver, loan_id, delay_seconds=delay_seconds, logger=log
    )

    with fast_dom_scan(driver):
        rows = _extract_payment_history_rows(driver)
    attempt_rows = _collect_payment_attempt_rows_fast(
        driver, loan_id=loan_id, logger=log
    )
    blocking = find_blocking_payment_history(rows, attempt_rows)

    if not blocking:
        _expand_payment_history_details(driver, logger=log, today_only=True)
        with fast_dom_scan(driver):
            rows = _extract_payment_history_rows(driver)
        attempt_rows = _collect_payment_attempt_rows_fast(
            driver, loan_id=loan_id, logger=log
        )
        blocking = find_blocking_payment_history(rows, attempt_rows)

    if not blocking and not attempt_rows:
        attempt_rows = _collect_payment_attempt_rows_deep(
            driver, loan_id=loan_id, logger=log
        )
        blocking = find_blocking_payment_history(rows, attempt_rows)

    _set_loan_scan_cache(driver, loan_id, attempt_rows)
    LAST_SCAN_COUNTS[str(loan_id)] = (len(rows), len(attempt_rows))
    elapsed = time.monotonic() - started
    log.info(
        "Loan %s — Payment History scan: %s row(s), %s attempt row(s) (%.1fs); today: %s",
        loan_id,
        len(rows),
        len(attempt_rows),
        elapsed,
        _today_history_rows_summary(rows),
    )
    if blocking:
        block_type = blocking.get("block_type")
        row = blocking.get("row") or {}
        if block_type == NEEDS_REVIEW_STATUS:
            log.warning(
                "Loan %s — payment dated today with an unreadable status: %s",
                loan_id,
                _format_already_paid_message(row),
            )
        elif block_type == "already_attempted":
            log.info(
                "Loan %s — blocking attempt from Payment History: %s",
                loan_id,
                _format_already_attempted_message(row),
            )
        elif block_type == "already_paid":
            log.info(
                "Loan %s — blocking payment from Payment History: %s",
                loan_id,
                _format_already_paid_message(row),
            )
    elif attempt_rows:
        _log_nonblocking_attempt_rows(loan_id, attempt_rows, log)
    return blocking


def scan_scheduled_payments_attempts_before_charge(
    driver: webdriver.Chrome,
    loan_id: str,
    logger: logging.Logger | None = None,
) -> dict[str, str] | None:
    """Reuse history-gate attempt rows — no second DOM crawl on the same loan page."""
    log = logger or logging.getLogger(__name__)
    attempt_rows = _get_loan_scan_cache(driver, loan_id)
    if attempt_rows is None:
        attempt_rows = _collect_payment_attempt_rows_fast(
            driver, loan_id=loan_id, logger=log
        )
    blocking = find_blocking_payment_attempt_today(attempt_rows)
    if blocking:
        log.info(
            "Loan %s — blocking attempt from Scheduled Payments (cached): %s",
            loan_id,
            _format_already_attempted_message(blocking),
        )
    return blocking


def close_visible_modals(driver: webdriver.Chrome, delay_seconds: float = 0) -> None:
    for selector in (
        ".reveal-modal.open .close-reveal-modal",
        ".reveal-modal.open .close-reveal-modal-no-style",
    ):
        for button in driver.find_elements(By.CSS_SELECTOR, selector):
            try:
                if button.is_displayed():
                    button.click()
                    step_delay(delay_seconds if delay_seconds > 0 else 0.5)
            except WebDriverException:
                pass


def read_flash_message(driver: webdriver.Chrome) -> str:
    wait = wait_for(driver, FLASH_MESSAGE_WAIT_SECONDS)
    modal = wait.until(EC.visibility_of_element_located((By.ID, "modal-flash-messages")))
    notice = modal.find_element(By.CSS_SELECTOR, "p.notice span")
    message = notice.text.strip() or notice.get_attribute("textContent").strip()
    return message


def _finish_skip(
    driver: webdriver.Chrome,
    loan_id: str,
    result: dict[str, str],
    logger: logging.Logger,
    delay_seconds: float = 0,
) -> dict[str, str]:
    """Record skip, clean up UI, and return so the worker moves to the next CSV row."""
    logger.info(
        "Loan %s skipped (%s) — continuing to next loan",
        loan_id,
        STATUS_LABELS.get(result.get("status", ""), result.get("status", "")),
    )
    close_visible_modals(driver, delay_seconds)
    step_delay(delay_seconds if delay_seconds > 0 else 0.5)
    return result


def _settle_confirm_modal(driver: webdriver.Chrome) -> None:
    """Let the Confirm payment box finish opening before its submit is clicked (v2.0.17).

    Called right after the explicit visibility wait for the box; pauses
    CONFIRM_MODAL_SETTLE_SECONDS so the click does not land mid-animation.
    """
    time.sleep(CONFIRM_MODAL_SETTLE_SECONDS)


def _click_pre_submit(driver, wait, loan_id, amount, log, delay_seconds: float = 0) -> None:
    """Click MAKE PAYMENT (#pre-submit). It only opens the Confirm box - it never charges.

    v2.0.17: if a leftover PrivateCompany2 box (div.reveal-modal-bg) covers it, close the box, reload
    the loan page for real, re-open Scheduled Payments, re-type the amount and click once
    more. A second block raises as before (row = error, nothing sent).
    """
    try:
        wait.until(EC.element_to_be_clickable((By.ID, PRE_SUBMIT_BUTTON_ID))).click()
        return
    except ElementClickInterceptedException as exc:
        log.warning(
            "Loan %s — MAKE PAYMENT was covered by a PrivateCompany2 box (%s); closing it and reloading once",
            loan_id,
            "reveal-modal-bg" if "reveal-modal-bg" in str(exc) else "other element",
        )
    reload_loan_page(driver, loan_id)
    activate_scheduled_payments_for_take_payment(
        driver, loan_id, delay_seconds=delay_seconds, logger=log
    )
    amount_input = driver.find_element(By.ID, SCHEDULED_PAYMENTS_AMOUNT_ID)
    amount_input.clear()
    amount_input.send_keys(amount)
    step_delay(delay_seconds)
    wait.until(EC.element_to_be_clickable((By.ID, PRE_SUBMIT_BUTTON_ID))).click()


def process_payment(
    driver: webdriver.Chrome,
    loan_id: str,
    amount: str,
    logger: logging.Logger | None = None,
    delay_seconds: float = 0,
    escalation_limit: float = ESCALATION_AMOUNT_LIMIT,
    privatecompany2_store: str | None = None,
    dealer: str | None = None,
    privatecompany1_recheck: bool = True,
    stop_event=None,
    recheck_wait_seconds: float | None = None,
    runs_dir: Path | str | None = None,
) -> dict[str, str]:
    log = logger or logging.getLogger(__name__)
    if privatecompany2_store:
        apply_dealer_slug(privatecompany2_store, module=sys.modules[__name__])
    result = {
        "loan_id": loan_id,
        "amount": amount,
        "dealer": dealer or "",
        "status": "error",
        "message": "",
        "processed_at": datetime.now().isoformat(timespec="seconds"),
    }

    if is_escalation_amount(amount, escalation_limit):
        parsed = parse_amount(amount)
        result["status"] = "escalation_account"
        result["message"] = (
            f"Payment amount ${parsed:,.2f} exceeds ${escalation_limit:,.2f} limit. "
            "Skipped — escalation account."
        )
        log.info("Loan %s escalated — amount $%s exceeds $%s", loan_id, amount, escalation_limit)
        return _finish_skip(driver, loan_id, result, log, delay_seconds)

    submitted = False
    try:
        started = time.monotonic()
        _clear_loan_scan_cache(driver)
        blocking = scan_payment_history_before_take_payment(
            driver, loan_id, logger=log, delay_seconds=delay_seconds
        )
        if blocking:
            block_type = blocking.get("block_type")
            row = blocking.get("row") or {}
            if block_type == NEEDS_REVIEW_STATUS:
                result["status"] = NEEDS_REVIEW_STATUS
                result["message"] = (
                    "Not charged - PrivateCompany2 shows a payment dated today whose status could not be read. "
                    "Check PrivateCompany2 before charging. Row: " + _format_already_paid_message(row)
                )
                log.warning("Loan %s needs review: %s", loan_id, result["message"])
            elif block_type == "already_attempted":
                result["status"] = "already_attempted"
                result["message"] = _format_already_attempted_message(row)
                log.info(
                    "Loan %s skipped — transaction already attempted today: %s",
                    loan_id,
                    result["message"],
                )
            else:
                result["status"] = "already_paid"
                result["message"] = _format_already_paid_message(row)
                log.info(
                    "Loan %s skipped — already paid today: %s",
                    loan_id,
                    result["message"],
                )
            log.info(
                "Loan %s timing: total=%.1fs (skipped)",
                loan_id,
                time.monotonic() - started,
            )
            return _finish_skip(driver, loan_id, result, log, delay_seconds)

        pre_counts = LAST_SCAN_COUNTS.get(str(loan_id))
        if pre_counts is not None:
            result["_pre_counts"] = pre_counts
        log.info("Processing loan %s for $%s", loan_id, amount)
        activate_scheduled_payments_for_take_payment(
            driver, loan_id, delay_seconds=delay_seconds, logger=log
        )
        sp_attempt = scan_scheduled_payments_attempts_before_charge(
            driver, loan_id, logger=log
        )
        if sp_attempt:
            result["status"] = "already_attempted"
            result["message"] = _format_already_attempted_message(sp_attempt)
            log.info(
                "Loan %s skipped — transaction already attempted today: %s",
                loan_id,
                result["message"],
            )
            log.info(
                "Loan %s timing: total=%.1fs (skipped)",
                loan_id,
                time.monotonic() - started,
            )
            return _finish_skip(driver, loan_id, result, log, delay_seconds)

        wait = wait_for(driver)
        amount_input = driver.find_element(By.ID, SCHEDULED_PAYMENTS_AMOUNT_ID)
        amount_input.clear()
        amount_input.send_keys(amount)
        step_delay(delay_seconds)
        _click_pre_submit(driver, wait, loan_id, amount, log, delay_seconds)
        step_delay(delay_seconds)
        wait.until(EC.visibility_of_element_located((By.ID, CONFIRM_MODAL_ID)))
        _settle_confirm_modal(driver)
        step_delay(delay_seconds)
        submit_btn = wait.until(
            EC.element_to_be_clickable((By.ID, "admin_scheduled_payment_form_submit"))
        )
        # 2026-11-09 (L1): from this click on, the card may have been charged. Nothing
        # after it may end as a retryable "error" - see _after_submit_problem.
        submitted = True
        try:
            submit_btn.click()
        except ElementClickInterceptedException:
            submitted = False   # an intercepted click never reaches PrivateCompany2 - safe to retry
            raise
        try:
            step_delay(delay_seconds)
            result["message"] = read_flash_message(driver)
            result["status"] = classify_payment_result(result["message"])
            if result["status"] == "error":
                # 2026-11-09 (Grok): PrivateCompany2 answered with an error-like text after submit was
                # clicked. Never retry that - a person checks it.
                result["status"] = NEEDS_REVIEW_STATUS
                result["message"] = (
                    "PrivateCompany2 replied after submit with an unclear message - NOT retried, may or may "
                    "not be charged. Check PrivateCompany2 before charging again. PrivateCompany2 said: "
                    + result["message"]
                )
            log.info("Loan %s -> %s", loan_id, result["status"])
            step_delay(delay_seconds if delay_seconds > 0 else POST_PAYMENT_PAUSE_SECONDS)
            close_visible_modals(driver, delay_seconds)
            step_delay(delay_seconds)
        except Exception as exc:   # noqa: BLE001 - every post-submit failure is handled the same way
            _after_submit_problem(result, exc, loan_id, log, driver=driver, runs_dir=runs_dir)
            _finish_privatecompany1_no_answer_if_needed(
                driver, result, loan_id, amount, log,
                delay_seconds=delay_seconds, escalation_limit=escalation_limit,
                privatecompany2_store=privatecompany2_store, dealer=dealer, privatecompany1_recheck=privatecompany1_recheck,
                stop_event=stop_event, recheck_wait_seconds=recheck_wait_seconds,
                runs_dir=runs_dir,
            )
        log.info(
            "Loan %s timing: total=%.1fs",
            loan_id,
            time.monotonic() - started,
        )
    except TakePaymentUnavailableError as exc:
        result["message"] = str(exc)
        result["status"] = "error"
        log.error("Loan %s take payment unavailable: %s", loan_id, exc)
    except TimeoutException as exc:
        if submitted:
            _after_submit_problem(result, exc, loan_id, log, driver=driver, runs_dir=runs_dir)
            _finish_privatecompany1_no_answer_if_needed(
                driver, result, loan_id, amount, log,
                delay_seconds=delay_seconds, escalation_limit=escalation_limit,
                privatecompany2_store=privatecompany2_store, dealer=dealer, privatecompany1_recheck=privatecompany1_recheck,
                stop_event=stop_event, recheck_wait_seconds=recheck_wait_seconds,
                runs_dir=runs_dir,
            )
        else:
            result["message"] = f"Timed out waiting for page element: {exc}"
            result["status"] = "error"
            log.error("Loan %s timed out: %s", loan_id, exc)
    except WebDriverException as exc:
        if submitted:
            _after_submit_problem(result, exc, loan_id, log, driver=driver, runs_dir=runs_dir)
            _finish_privatecompany1_no_answer_if_needed(
                driver, result, loan_id, amount, log,
                delay_seconds=delay_seconds, escalation_limit=escalation_limit,
                privatecompany2_store=privatecompany2_store, dealer=dealer, privatecompany1_recheck=privatecompany1_recheck,
                stop_event=stop_event, recheck_wait_seconds=recheck_wait_seconds,
                runs_dir=runs_dir,
            )
        else:
            result["message"] = f"Browser error: {exc}"
            result["status"] = "error"
            log.error("Loan %s browser error: %s", loan_id, exc)

    return result


def _after_submit_problem(
    result: dict[str, str],
    exc: BaseException,
    loan_id: str,
    log: logging.Logger,
    driver=None,
    runs_dir: Path | str | None = None,
) -> None:
    """Something failed after the final submit click (L1, 2026-11-09).

    The card may already be charged, so this row is never retried (no status
    "error", and the message carries none of the retry markers). If PrivateCompany2's
    answer was already read, that answer stands; otherwise it is Needs Review
    and the same worker immediately re-checks this loan (2026-11-11).
    """
    # Plain words only: no exception class names or text, so no retry marker can match.
    detail = "page wait ran out" if isinstance(exc, TimeoutException) else "browser problem"
    if result.get("status") not in ("", "error", None):
        log.warning(
            "Loan %s -> %s kept; cleanup after submit failed (%s) - not retried",
            loan_id,
            result["status"],
            detail,
        )
        return
    result["status"] = NEEDS_REVIEW_STATUS
    result["message"] = (
        "Submit was clicked but PrivateCompany2 gave no answer - NOT retried, may or may not be charged. "
        f"Check this loan's PrivateCompany2 payment history before charging again ({detail})."
    )
    result["_no_answer"] = time.time()
    if driver is not None:
        save_no_answer_snapshot(driver, loan_id, log, runs_dir=runs_dir)
    log.warning("Loan %s needs review: %s", loan_id, result["message"])


def _finish_privatecompany1_no_answer_if_needed(
    driver,
    result: dict,
    loan_id: str,
    amount: str,
    log: logging.Logger,
    *,
    delay_seconds: float,
    escalation_limit: float,
    privatecompany2_store,
    dealer,
    privatecompany1_recheck: bool,
    stop_event,
    recheck_wait_seconds,
    runs_dir,
) -> dict:
    """If this Submit got no answer, resolve it now in this worker (Owner, 2026-11-11)."""
    if not privatecompany1_recheck or "_no_answer" not in result:
        return result
    payment = {
        "loan_id": loan_id,
        "amount": amount,
        "privatecompany2_store": privatecompany2_store,
        "dealer": dealer,
    }
    resolved = recheck_no_answer(
        driver,
        payment,
        result,
        log,
        delay_seconds=delay_seconds,
        escalation_limit=escalation_limit,
        stop_event=stop_event,
        wait_seconds=recheck_wait_seconds,
        runs_dir=runs_dir,
    )
    result.clear()
    result.update(resolved)
    return result


def save_no_answer_evidence(
    driver,
    loan_id: str,
    runs_dir: Path | str,
    tag: str = "first",
    log: logging.Logger | None = None,
) -> dict:
    """Save screenshot + URL + page text under the run folder. Never raises."""
    log = log or logging.getLogger(__name__)
    folder = Path(runs_dir) / NO_ANSWER_EVIDENCE_DIRNAME
    png = ""
    page_path = ""
    url = ""
    body = ""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_id = re.sub(r"[^\w.-]+", "_", str(loan_id)) or "unknown"
        safe_tag = re.sub(r"[^\w.-]+", "_", str(tag) or "first")
        base = folder / f"{safe_id}_{safe_tag}_{stamp}"
        png = str(base) + ".png"
        page_path = str(base.with_suffix(".txt"))
        try:
            url = str(getattr(driver, "current_url", "") or "")
        except Exception:
            url = "(url unreadable)"
        try:
            raw = driver.execute_script(
                "return (document.body && (document.body.innerText || document.body.textContent)) || '';"
            )
            body = raw[:8000] if isinstance(raw, str) else ""
            if not body:
                raise TypeError("execute_script did not return page text")
        except Exception:
            try:
                el = driver.find_element(By.TAG_NAME, "body")
                body = (el.text or el.get_attribute("textContent") or "")[:8000]
            except Exception:
                try:
                    body = str(getattr(driver, "page_source", "") or "")[:8000]
                except Exception:
                    body = "(page text unreadable)"
        try:
            driver.save_screenshot(png)
        except Exception as exc:
            log.warning("Loan %s: could not save no-answer screenshot: %s", loan_id, exc)
        try:
            Path(page_path).write_text(f"loan_id={loan_id}\nurl={url}\n\n{body}", encoding="utf-8")
        except OSError as exc:
            log.warning("Loan %s: could not save no-answer page text: %s", loan_id, exc)
        log.info("Loan %s: saved no-answer evidence under %s", loan_id, base)
    except Exception as exc:
        log.warning("Loan %s: no-answer evidence failed: %s", loan_id, exc)
    return {"screenshot": png, "page": page_path, "url": url}


def save_no_answer_snapshot(
    driver,
    loan_id: str,
    log: logging.Logger | None = None,
    runs_dir: Path | str | None = None,
) -> Path | None:
    """Save screenshot + URL + page text for a no-answer Submit into the run folder."""
    log = log or logging.getLogger(__name__)
    folder = Path(runs_dir) if runs_dir else CURRENT_RUNS_DIR
    if folder is None:
        log.warning("Loan %s: no run folder set - skipping no-answer snapshot", loan_id)
        return None
    saved = save_no_answer_evidence(driver, loan_id, folder, "first", log)
    page = saved.get("page") or ""
    return Path(page).with_suffix("") if page else folder


def amounts_match(left, right) -> bool:
    try:
        return abs(parse_amount(str(left)) - parse_amount(str(right))) < 0.015
    except (TypeError, ValueError):
        return False


def _row_datetime(row: dict) -> datetime | None:
    return _parse_payment_history_datetime(row.get("payment_date") or "") or _parse_payment_attempt_datetime(
        row.get("attempt_date") or ""
    )


def row_matches_click(row: dict, amount, clicked_ts: float) -> bool:
    """True when this history row looks like the payment from the no-answer Submit.

    PrivateCompany2 stamps are often EST; this machine runs America/Chicago. Allow a small
    skew before the click and a few hours after so TZ differences do not miss it.
    Amount must also match when the row has one (required for Captured / Declined).
    """
    if not clicked_ts:
        return False
    dt = _row_datetime(row)
    if dt is None:
        return False
    clicked = datetime.fromtimestamp(clicked_ts)
    delta = (dt - clicked).total_seconds()
    if delta < -120 or delta > 3 * 3600:
        return False
    row_amt = row.get("amount")
    if row_amt:
        return amounts_match(row_amt, amount)
    return False


def maybe_emit_no_answer_rate_alert(
    st: dict,
    emit=None,
    log: logging.Logger | None = None,
) -> str | None:
    """WARN after the first 100 loans if more than 10% got no answer on Submit.

    Writes a distinctive log line (NO_ANSWER_RATE_ALERT) and a flag file in the
    run folder so the chain / morning routine can see it. Fires once per run.
    """
    if st.get("_no_answer_rate_alerted"):
        return None
    results = st.get("results") or []
    total = len(results)
    if total < NO_ANSWER_RATE_ALERT_AFTER:
        return None
    n = sum(1 for row in results if row.get("first_submit_no_answer"))
    rate = n / total if total else 0.0
    if rate <= NO_ANSWER_RATE_ALERT_THRESHOLD:
        return None
    msg = (
        f"{NO_ANSWER_RATE_ALERT_TAG}: {n}/{total} loans ({rate:.1%}) got no answer from PrivateCompany2 "
        f"after Submit (threshold {NO_ANSWER_RATE_ALERT_THRESHOLD:.0%} after "
        f"{NO_ANSWER_RATE_ALERT_AFTER} loans)"
    )
    st["_no_answer_rate_alerted"] = True
    if log is not None:
        log.warning(msg)
    else:
        logging.getLogger(__name__).warning(msg)
    if emit is not None:
        try:
            emit({"type": "log", "level": "warning", "message": msg})
        except Exception:  # noqa: BLE001
            pass
    runs_dir = st.get("runs_dir") or st.get("output_dir")
    if runs_dir:
        try:
            flag_dir = Path(runs_dir)
            flag_dir.mkdir(parents=True, exist_ok=True)
            (flag_dir / "no_answer_rate_alert.txt").write_text(msg + "\n", encoding="utf-8")
        except OSError:
            pass
    return msg


# ----------------------------------------------------------------------------- 2026-11-11 (Owner)
_INTERNAL_KEYS = ("_no_answer", "_pre_counts")


def strip_internal(result: dict) -> dict:
    for k in _INTERNAL_KEYS:
        result.pop(k, None)
    return result


def is_error_opening_page(result: dict) -> bool:
    """The loan's Payment History page never opened (checked before any charge, so nothing was charged)."""
    msg = str(result.get("message") or "").lower()
    return (str(result.get("status") or "") == "error"
            and "navigate to payment history" in msg and "failed after" in msg)


def mark_error_opening_page(result: dict) -> dict:
    """Own label instead of a plain error: counted, and never sent to the end-of-run retry pass (which drops rows)."""
    result["status"] = ERROR_OPENING_PAGE_STATUS
    result["message"] = ("Error Opening Page - PrivateCompany2 would not open this loan's page after every retry, so it was not "
                         "charged. Check the loan in PrivateCompany2 (store on the sheet, loan closed or moved).")
    return result


def _interruptible_sleep(seconds, sleep, clock, stopped, log, loan_id, why, heartbeat=None) -> None:
    if seconds <= 0:
        return
    log.info("Loan %s no-answer re-check: waiting %.0fs %s", loan_id, seconds, why)
    end = clock() + seconds
    # Hard cap on slices (Grok 2026-11-11): a clock that jumps back, or a fake clock that does not
    # advance, can never turn this into an endless loop (the 12.5 GB test hang).
    slices_left = int(seconds) + 5
    while clock() < end and not stopped() and slices_left > 0:
        slices_left -= 1
        if heartbeat is not None:
            try:
                heartbeat({"loan_id": loan_id, "remaining": end - clock()})
            except Exception:
                pass
        sleep(min(1.0, max(0.0, end - clock())))


def _apply_history_after_no_answer(
    out: dict,
    blocking: dict,
    amount,
    clicked: float,
    log: logging.Logger,
    loan_id: str,
) -> dict:
    """Map a Payment History hit after a no-answer Submit to the result Owner asked for."""
    row = blocking.get("row") or {}
    kind = blocking.get("block_type")
    status_l = (row.get("status") or "").strip().lower()
    amount_ok = amounts_match(row.get("amount"), amount) if row.get("amount") else False
    time_ok = row_matches_click(row, amount, clicked) if clicked else False
    if kind == "already_paid":
        # Approved + same amount is this click (Captured). Pending stays Already Paid.
        if "approved" in status_l and amount_ok:
            out["status"] = "success"
            out["message"] = (
                "Captured - PrivateCompany2 posted this payment after the no-answer Submit: "
                + _format_already_paid_message(row)
            )
        else:
            out["status"] = "already_paid"
            out["message"] = (
                "Already Paid - PrivateCompany2 shows a payment today after the no-answer Submit: "
                + _format_already_paid_message(row)
            )
    elif kind == "already_attempted":
        status_l = (row.get("status") or "").strip().lower()
        if "declined" in status_l and (amount_ok or time_ok):
            out["status"] = "declined"
            out["message"] = (
                "Declined - PrivateCompany2 posted this decline after the no-answer Submit: "
                + _format_already_attempted_message(row)
            )
        else:
            out["status"] = "already_attempted"
            out["message"] = (
                "Already Attempted - PrivateCompany2 shows today's attempt after the no-answer Submit: "
                + _format_already_attempted_message(row)
            )
    else:
        out["status"] = NEEDS_REVIEW_STATUS
        out["message"] = (
            "Needs Review - PrivateCompany2 shows a payment today it could not read - NOT charged again. "
            + _format_already_paid_message(row)
        )
    log.info("Loan %s no-answer re-check -> %s", loan_id, out["status"])
    return out


def recheck_no_answer(
    driver,
    payment: dict,
    first: dict,
    logger: logging.Logger | None = None,
    *,
    delay_seconds: float = 0,
    escalation_limit: float = ESCALATION_AMOUNT_LIMIT,
    charge=None,
    scan=None,
    sleep=time.sleep,
    clock=time.time,
    stop_event=None,
    wait_seconds: float | None = None,
    second_wait_seconds: float | None = None,
    runs_dir: Path | str | None = None,
    user_stopped=None,
    heartbeat=None,
    on_no_answer_again=None,
) -> dict:
    """PrivateCompany1 re-check after a Submit flash timeout, in the same worker (2026-11-11, Owner).

    Called right after that contract's 45s flash wait times out - nothing is parked for later.
    stop_event is honored only as a user Stop (wind-down must not set it).

    After at least ``wait_seconds`` (default NO_ANSWER_RECHECK_WAIT_SECONDS = 30):
      - approved/pending today -> Already Paid, or Captured if amount and time match this click;
      - declined today -> Already Attempted, or Declined if amount and time match this click;
      - attempt row today -> Already Attempted;
      - unreadable today-row, or payment/attempt row counts changed -> Needs Review, not charged;
      - nothing at all -> wait ~15s, read once more; still nothing and counts unchanged -> ONE
        more charge via process_payment (which scans again before Submit, with privatecompany1_recheck
        off so this cannot recurse). No answer again -> Needs Review, never a third try.
    """
    log = logger or logging.getLogger(__name__)

    def _charge(drv, loan_id, amount, **kwargs):
        kwargs.setdefault("privatecompany1_recheck", False)
        return process_payment(drv, loan_id, amount, **kwargs)

    charge = charge or _charge
    scan = scan or scan_payment_history_before_take_payment
    loan_id = str(payment.get("loan_id") or first.get("loan_id") or "")
    amount = payment.get("amount", first.get("amount", ""))
    out = strip_internal(dict(first))
    out["first_submit_no_answer"] = True
    clicked = float(first.get("_no_answer") or 0)
    pre = first.get("_pre_counts")
    first_wait = float(
        NO_ANSWER_RECHECK_WAIT_SECONDS if wait_seconds is None else wait_seconds
    )
    second_wait = float(
        NO_ANSWER_SECOND_READ_WAIT_SECONDS if second_wait_seconds is None else second_wait_seconds
    )

    def stopped() -> bool:
        # User Stop only (callable or user_stop.flag via the callable). A wind-down
        # stop_event must not cancel this re-check (11/11 bug).
        if user_stopped is not None:
            try:
                return bool(user_stopped())
            except Exception:
                return False
        return False

    def do_scan():
        try:
            if payment.get("privatecompany2_store"):
                apply_dealer_slug(payment["privatecompany2_store"], module=sys.modules[__name__])
            _clear_loan_scan_cache(driver)
            blocking = scan(driver, loan_id, logger=log, delay_seconds=delay_seconds)
            now_counts = LAST_SCAN_COUNTS.get(loan_id)
            return blocking, now_counts, None
        except Exception as exc:  # noqa: BLE001 - unreadable = never charge again
            return None, None, exc

    def counts_ok(now_counts) -> bool:
        return bool(pre) and bool(now_counts) and tuple(now_counts) == tuple(pre)

    # Never wait longer than first_wait, even if the click stamp and clock disagree (Grok 2026-11-11).
    remaining = min(first_wait, clicked + first_wait - clock()) if clicked else first_wait
    _interruptible_sleep(
        remaining, sleep, clock, stopped, log, loan_id, "so PrivateCompany2 can post the first click",
        heartbeat=heartbeat,
    )
    if stopped():
        out["message"] = "Bot stopped by user before the re-check - NOT charged again. " + out.get("message", "")
        return out

    blocking, now_counts, err = do_scan()
    if err is not None:
        out["message"] = (
            "Re-check could not be read (" + type(err).__name__ + ") - NOT charged again. "
            + out.get("message", "")
        )
        log.warning("Loan %s re-check failed - stays Needs Review", loan_id)
        return out
    if blocking:
        return _apply_history_after_no_answer(out, blocking, amount, clicked, log, loan_id)
    if not counts_ok(now_counts):
        if not pre or not now_counts:
            out["message"] = (
                "Re-check could not compare PrivateCompany2 before and after the click - NOT charged again. "
                + out.get("message", "")
            )
        else:
            out["message"] = (
                f"Re-check: PrivateCompany2 rows changed since the click ({pre[0]}/{pre[1]} -> "
                f"{now_counts[0]}/{now_counts[1]} payment/attempt rows) - NOT charged again."
            )
            log.warning(
                "Loan %s re-check: row count changed %s -> %s - not charged again",
                loan_id, pre, now_counts,
            )
        return out

    # Nothing dated today and counts match. Wait once more, then re-read.
    _interruptible_sleep(
        second_wait, sleep, clock, stopped, log, loan_id, "and re-reading Payment History once more",
        heartbeat=heartbeat,
    )
    if stopped():
        out["message"] = "Bot stopped by user before the retry - NOT charged again. " + out.get("message", "")
        return out
    blocking, now_counts, err = do_scan()
    if err is not None:
        out["message"] = (
            "Second re-check could not be read (" + type(err).__name__ + ") - NOT charged again. "
            + out.get("message", "")
        )
        log.warning("Loan %s second re-check failed - stays Needs Review", loan_id)
        return out
    if blocking:
        return _apply_history_after_no_answer(out, blocking, amount, clicked, log, loan_id)
    if not counts_ok(now_counts):
        if not pre or not now_counts:
            out["message"] = (
                "Second re-check could not compare PrivateCompany2 before and after the click - NOT charged again. "
                + out.get("message", "")
            )
        else:
            out["message"] = (
                f"Second re-check: PrivateCompany2 rows changed since the click ({pre[0]}/{pre[1]} -> "
                f"{now_counts[0]}/{now_counts[1]} payment/attempt rows) - NOT charged again."
            )
            log.warning(
                "Loan %s second re-check: row count changed %s -> %s - not charged again",
                loan_id, pre, now_counts,
            )
        return out

    if stopped():
        out["message"] = "Bot stopped by user before the retry - NOT charged again. " + out.get("message", "")
        return out

    log.info("Loan %s re-check: nothing in PrivateCompany2 since the click (%s rows) - charging once more", loan_id, now_counts)
    # 2026-11-28 (v2.0.17): the first try's Confirm box can still be open; its dark background
    # blocked every retry (24 loans on 11/28). Close it now; the retry's own Payment History
    # scan then does a real page reload (navigate_to_payment_history -> reload_loan_page,
    # because the browser is already on this loan), so the retry starts on a fresh page.
    try:
        close_visible_modals(driver)
    except Exception as exc:  # noqa: BLE001 - the reload in the retry's scan clears it anyway
        log.warning("Loan %s: closing the Confirm box before retry failed (%s)", loan_id, type(exc).__name__)
    second = charge(
        driver,
        loan_id,
        amount,
        logger=log,
        delay_seconds=delay_seconds,
        escalation_limit=escalation_limit,
        privatecompany2_store=payment.get("privatecompany2_store"),
        dealer=payment.get("dealer"),
        privatecompany1_recheck=False,
    )
    no_answer_again = "_no_answer" in second
    second = strip_internal(dict(second))
    second["first_submit_no_answer"] = True
    if no_answer_again:
        if on_no_answer_again is not None:
            try:
                on_no_answer_again()
            except Exception:
                pass
        second["message"] = (
            "No answer from PrivateCompany2 on the first click or the retry - NOT tried a third time. "
            "Check this loan's PrivateCompany2 payment history."
        )
    else:
        second["message"] = (
            "Retried once (PrivateCompany2 showed no attempt from the first click): "
            + str(second.get("message") or "")
        )
    return second


def write_results(results: list[dict[str, str]], output_path: Path) -> None:
    fieldnames = [
        "worker_id",
        "loan_id",
        "amount",
        "dealer",
        "status",
        "message",
        "processed_at",
    ]
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)


def summarize_results(results: list[dict[str, str]]) -> dict[str, int | float]:
    counts = {key: 0 for key in STATUS_LABELS}
    total_amount = 0.0
    captured_amount = 0.0

    for row in results:
        status = row.get("status", "other")
        counts[status] = counts.get(status, 0) + 1
        try:
            amount = float(str(row.get("amount", "0")).replace(",", "").replace("$", ""))
        except ValueError:
            amount = 0.0
        total_amount += amount
        if status == "success":
            captured_amount += amount

    return {
        "total": len(results),
        **counts,
        "total_amount": round(total_amount, 2),
        "captured_amount": round(captured_amount, 2),
    }
