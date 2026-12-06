"""Core PrivateCompany2 loan modification automation logic."""

from __future__ import annotations

import csv
import logging
import sys
import time
from configparser import ConfigParser
from datetime import datetime
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

logger = logging.getLogger(__name__)

from command_center.hub_bot_paths import app_base_dir, default_config_path
from command_center.privatecompany2_stores import apply_dealer_slug, parse_csv_row_dealer


BASE_DIR = app_base_dir(__file__)
SIGN_IN_URL = "https://www.privatecompany2.example.com/users/sign_in"
DEALER_SLUG = "<dealer-store-2>"
DEFAULT_INPUT_CSV = BASE_DIR / "payments.csv"
DEFAULT_CONFIG = default_config_path(__file__)
DEFAULT_RESULTS = BASE_DIR / "payment_results.csv"
ELEMENT_WAIT_SECONDS = 10
PAGE_LOAD_WAIT_SECONDS = 45
APPLY_DISCOUNT_WAIT_SECONDS = 30
NAVIGATE_MAX_ATTEMPTS = 3
FLASH_MESSAGE_WAIT_SECONDS = 10
POST_ACTION_PAUSE_SECONDS = 0.35
SUBMISSION_MAX_ATTEMPTS = 2
SUBMISSION_VERIFY_ATTEMPTS = 2
SUBMISSION_VERIFY_PAUSE_SECONDS = 2.0
# Private value (a cap limited price); production reads the real number from private config. 0 in this public copy fails closed: 
# every amount counts as over the limit, so it is skipped and reported, never posted.
ESCALATION_AMOUNT_LIMIT = 0.0
DISCOUNT_AMOUNT_LIMIT = 0.0
HEADLESS_WINDOW_SIZE = (1920, 1080)
CONFIRM_CLOSE_WAIT_SECONDS = 8.0

STATUS_LABELS = {
    "success": "Payment Applied",
    "already_applied": "Already Applied",
    "no_first_payment": "No First Payment",
    "escalation_account": "Escalation",
    "over_cap": "Over Cap Limited Price",
    "needs_review": "Needs Review",
    "error": "Error",
    "pending": "Pending",
}

SAVED_NOT_VERIFIED_NOTE = (
    "Saved in PrivateCompany2 but not verified \u2014 check Payment History before rerun"
)


class DiscountSavedNotVerified(Exception):
    """Save was clicked in PrivateCompany2 but the bot could not verify the result.

    Never resubmit after this: the discount may already be posted.
    """


CSV_TEMPLATE_HEADERS = ("Loan Id", "Amount", "Dealer")
CSV_TEMPLATE_SAMPLE_ROW = ("<LOAN_ID>", "<AMOUNT>", "Store 2")

LOAN_MOD_DEALER_ALLOWED = ("2", "3")


def _dealer_column_key(normalized: dict[str, str]) -> str | None:
    for alias in ("dealer", "store", "privatecompany2 dealer", "privatecompany2 store"):
        key = normalized.get(alias)
        if key:
            return key
    return None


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
    raw = parser.get("rules", "escalation_limit", fallback=str(ESCALATION_AMOUNT_LIMIT))
    try:
        return float(str(raw).replace(",", "").replace("$", "").strip())
    except ValueError:
        return ESCALATION_AMOUNT_LIMIT


def parse_amount(amount: str) -> float:
    text = str(amount or "").replace(",", "").replace("$", "").strip()
    return float(text)


def is_escalation_amount(amount: str, limit: float) -> bool:
    try:
        return parse_amount(amount) > float(limit)
    except ValueError:
        return False


def read_payments(csv_path: Path) -> list[dict[str, str]]:
    if not csv_path.is_file():
        raise FileNotFoundError(f"Input CSV not found: {csv_path}")
    rows: list[dict[str, str]] = []
    with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV file has no header row")
        normalized = {
            (name or "").strip().lower(): (name or "").strip()
            for name in reader.fieldnames
        }
        loan_key = normalized.get("loan id") or normalized.get("loan_id")
        amount_key = normalized.get("amount")
        dealer_key = _dealer_column_key(normalized)
        if not loan_key or not amount_key or not dealer_key:
            raise ValueError("CSV must contain columns: Loan Id, Amount, Dealer")
        for index, row in enumerate(reader, start=2):
            loan_id = str(row.get(loan_key, "")).strip()
            amount = str(row.get(amount_key, "")).strip()
            dealer_raw = row.get(dealer_key)
            if loan_id.endswith(".0"):
                loan_id = loan_id[:-2]
            if not loan_id and not amount and not str(dealer_raw or "").strip():
                continue
            if not loan_id or not amount:
                raise ValueError(
                    f"Row {index}: both Loan Id and Amount are required"
                )
            dealer_fields = parse_csv_row_dealer(
                dealer_raw,
                allowed=LOAN_MOD_DEALER_ALLOWED,
                row_index=index,
            )
            rows.append({"loan_id": loan_id, "amount": amount, **dealer_fields})
    if not rows:
        raise ValueError("No loan modification rows found in CSV")
    return rows


def generate_template_csv(output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_TEMPLATE_HEADERS)
        writer.writerow(CSV_TEMPLATE_SAMPLE_ROW)
    return output_path


def split_into_chunks(items: list, worker_count: int) -> list[list]:
    count = max(1, min(int(worker_count), len(items) or 1))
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


def classify_modification_result(message: str) -> str:
    text = (message or "").strip().lower()
    if "discount was applied successfully" in text:
        return "success"
    error_tokens = ("error", "unable", "invalid", "failed", "can't", "cannot")
    if any(token in text for token in error_tokens):
        return "error"
    return "success" if text else "error"


def create_driver(headless: bool = False) -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    options.add_argument("--disable-notifications")
    options.add_argument("--disable-blink-features=AutomationControlled")
    if headless:
        options.add_argument("--headless=new")
        # 2026-11-25: headless Chrome ignores --start-maximized and ran at ~784x441, so PrivateCompany2's
        # modal + confirm 'Okay' sat off-screen under the backdrop and clicks did not register.
        options.add_argument(f"--window-size={HEADLESS_WINDOW_SIZE[0]},{HEADLESS_WINDOW_SIZE[1]}")

    try:
        driver = bind_safe_quit(webdriver.Chrome(options=options))
    except WebDriverException:
        wdm_root = Path.home() / ".wdm" / "drivers" / "chromedriver" / "win64"
        candidates = sorted(
            wdm_root.rglob("chromedriver.exe"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise
        driver = bind_safe_quit(
            webdriver.Chrome(service=Service(str(candidates[0])), options=options)
        )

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
        if seconds and seconds > 0:
            time.sleep(float(seconds))


def _wait_for_document_ready(
    driver: webdriver.Chrome, timeout: int = PAGE_LOAD_WAIT_SECONDS
) -> None:
    WebDriverWait(driver, timeout).until(
        lambda d: d.execute_script("return document.readyState") == "complete"
    )


def _click_element(driver: webdriver.Chrome, element) -> None:
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    step_delay(POST_ACTION_PAUSE_SECONDS)
    driver.execute_script("arguments[0].click();", element)


def open_payment_history_tab(
    driver: webdriver.Chrome, timeout: int = 20, delay_seconds: float = 0
) -> None:
    """Click the Payment History main tab and wait for the transaction table."""
    wait = WebDriverWait(driver, timeout)
    _wait_for_document_ready(driver, min(timeout, PAGE_LOAD_WAIT_SECONDS))
    panel_selector = "fieldset.payment-history table.transaction-table tbody"
    try:
        tab_link = wait.until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, 'a[href="#payment-history"]'))
        )
        _click_element(driver, tab_link)
    except TimeoutException as exc:
        raise TimeoutException(
            "Timed out clicking Payment History tab (href=#payment-history)"
        ) from exc
    try:
        wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, panel_selector)))
    except TimeoutException as exc:
        raise TimeoutException(
            "Timed out waiting for Payment History table tbody"
        ) from exc
    step_delay(delay_seconds)


def _find_loan_mod_tab_link(
    driver: webdriver.Chrome, loan_id: str, *, visible_only: bool = False
):
    """Find Loan Modification tab anchor (main bar or under #moretabs)."""
    selectors = (
        (
            By.CSS_SELECTOR,
            f'a[href="#loan-modification"][data-ajax-content-path*="/loans/{loan_id}/apply_discounts"]',
        ),
        (
            By.CSS_SELECTOR,
            '#moretabs a[href="#loan-modification"][data-ajax-content-path*="apply_discounts"]',
        ),
        (
            By.CSS_SELECTOR,
            'a[href="#loan-modification"][data-ajax-content-path*="apply_discounts"]',
        ),
        (By.CSS_SELECTOR, '#moretabs a[href="#loan-modification"]'),
        (By.CSS_SELECTOR, 'a[href="#loan-modification"]'),
        (By.PARTIAL_LINK_TEXT, "Loan Modification"),
    )
    for by, sel in selectors:
        for link in driver.find_elements(by, sel):
            try:
                if visible_only and not link.is_displayed():
                    continue
                return link
            except Exception:
                continue
    return None


def _moretabs_is_open(driver: webdriver.Chrome) -> bool:
    try:
        dropdown = driver.find_element(By.ID, "moretabs")
    except Exception:
        return False
    aria_hidden = (dropdown.get_attribute("aria-hidden") or "").strip().lower()
    if aria_hidden == "true":
        return False
    style = (dropdown.get_attribute("style") or "").lower()
    if "left: -99999px" in style or "display: none" in style or "display:none" in style:
        return False
    return aria_hidden == "false" or "top:" in style


def _open_more_tabs_menu(driver: webdriver.Chrome, timeout: int = 20) -> None:
    """
    Open the PrivateCompany2 loan details 'more' dropdown.

    Foundation uses hover (`data-options="is_hover:true"`), so a plain click often
    does not expose #moretabs links to Selenium.
    """
    wait = WebDriverWait(driver, timeout)
    more_triggers = (
        '#loan-details-tabs li.more-tabs a[data-dropdown="moretabs"]',
        '#loan-details-tabs li.more-tabs a[href="#more"]',
        'li.more-tabs a[data-dropdown="moretabs"]',
        'a[data-dropdown="moretabs"]',
    )
    last_exc: Exception | None = None
    for selector in more_triggers:
        try:
            trigger = wait.until(
                EC.presence_of_element_located((By.CSS_SELECTOR, selector))
            )
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center'});", trigger
            )
            step_delay(POST_ACTION_PAUSE_SECONDS)
            ActionChains(driver).move_to_element(trigger).pause(0.45).perform()
            step_delay(0.25)
            try:
                ActionChains(driver).move_to_element(trigger).click().perform()
            except Exception:
                driver.execute_script("arguments[0].click();", trigger)
            WebDriverWait(driver, timeout).until(
                lambda d: _moretabs_is_open(d)
                or _find_loan_mod_tab_link(d, "", visible_only=False) is not None
            )
            logger.info("Opened more tabs menu")
            return
        except TimeoutException as exc:
            last_exc = exc
            continue
    raise TimeoutException(
        f"Timed out opening more tabs menu: {last_exc}"
    ) from last_exc


def _click_loan_mod_tab_link(driver: webdriver.Chrome, tab_link, loan_id: str) -> None:
    """Click Loan Modification tab; JS click works when link is off-screen in dropdown."""
    try:
        if _moretabs_is_open(driver):
            parent = tab_link.find_element(By.XPATH, "./ancestor::ul[@id='moretabs']")
            ActionChains(driver).move_to_element(
                parent.find_element(By.XPATH, "..")
            ).perform()
            step_delay(0.15)
    except Exception:
        pass
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", tab_link)
    step_delay(POST_ACTION_PAUSE_SECONDS)
    driver.execute_script("arguments[0].click();", tab_link)
    logger.info("Loan %s — clicked Loan Modification tab link", loan_id)


def _activate_loan_modification_via_js(driver: webdriver.Chrome, loan_id: str) -> bool:
    """Last-resort: click hidden more-menu link or set hash for Foundation tabs."""
    ajax_path = f"/dealers/{DEALER_SLUG}/loans/{loan_id}/apply_discounts"
    return bool(
        driver.execute_script(
            """
            const ajaxPath = arguments[0];
            const selectors = [
                '#moretabs a[href="#loan-modification"][data-ajax-content-path*="apply_discounts"]',
                'a[href="#loan-modification"][data-ajax-content-path="' + ajaxPath + '"]',
                'a[href="#loan-modification"][data-ajax-content-path*="apply_discounts"]',
                '#moretabs a[href="#loan-modification"]',
                'a[href="#loan-modification"]',
            ];
            for (const sel of selectors) {
                const link = document.querySelector(sel);
                if (link) {
                    link.click();
                    return true;
                }
            }
            if (window.location.hash !== '#loan-modification') {
                window.location.hash = 'loan-modification';
            }
            return false;
            """,
            ajax_path,
        )
    )


def open_loan_modification_tab(
    driver: webdriver.Chrome,
    loan_id: str,
    timeout: int = APPLY_DISCOUNT_WAIT_SECONDS,
    delay_seconds: float = 0,
) -> None:
    """Open Loan Modification (main tab or more menu) and wait for Apply Discount."""
    wait = WebDriverWait(driver, timeout)
    _wait_for_document_ready(driver, min(timeout, PAGE_LOAD_WAIT_SECONDS))

    tab_link = _find_loan_mod_tab_link(driver, loan_id, visible_only=True)
    if tab_link is None:
        logger.info("Loan %s — Loan Modification not visible; opening more menu", loan_id)
        try:
            _open_more_tabs_menu(driver, timeout=min(timeout, 20))
        except TimeoutException:
            logger.warning("Loan %s — more menu hover/click failed; trying JS fallback", loan_id)
        tab_link = _find_loan_mod_tab_link(driver, loan_id, visible_only=False)

    if tab_link is None:
        logger.info("Loan %s — trying JS activation for Loan Modification tab", loan_id)
        _activate_loan_modification_via_js(driver, loan_id)
        step_delay(delay_seconds or 0.5)
    else:
        logger.info("Loan %s — clicking Loan Modification tab", loan_id)
        _click_loan_mod_tab_link(driver, tab_link, loan_id)
        step_delay(delay_seconds or 0.35)

    try:
        wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, "#loan-modification")))
        wait.until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, 'a[data-reveal-id="modal-apply-discount"]')
            )
        )
    except TimeoutException as exc:
        logger.info(
            "Loan %s — panel not ready after first attempt; reloading loan page", loan_id
        )
        driver.get(loan_url(loan_id))
        _wait_for_document_ready(driver)
        try:
            _open_more_tabs_menu(driver, timeout=min(timeout, 20))
        except TimeoutException:
            _activate_loan_modification_via_js(driver, loan_id)
        else:
            retry_link = _find_loan_mod_tab_link(driver, loan_id, visible_only=False)
            if retry_link is not None:
                _click_loan_mod_tab_link(driver, retry_link, loan_id)
            else:
                _activate_loan_modification_via_js(driver, loan_id)
        step_delay(delay_seconds or 0.5)
        try:
            wait.until(
                EC.visibility_of_element_located((By.CSS_SELECTOR, "#loan-modification"))
            )
            wait.until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, 'a[data-reveal-id="modal-apply-discount"]')
                )
            )
        except TimeoutException as exc2:
            raise TimeoutException(
                f"Timed out waiting for Loan Modification panel / Apply Discount link "
                f"(loan {loan_id})"
            ) from exc2

    logger.info("Loan %s — Loan Modification tab ready (Apply Discount visible)", loan_id)
    step_delay(delay_seconds)


def navigate_to_loan_tab(
    driver: webdriver.Chrome,
    loan_id: str,
    tab: str,
    delay_seconds: float = 0,
    max_attempts: int = NAVIGATE_MAX_ATTEMPTS,
) -> None:
    """Navigate to a loan page tab with retries and explicit tab activation."""
    if tab == "payment-history":
        url = payment_history_url(loan_id)
    elif tab == "loan-modification":
        url = loan_url(loan_id)
    else:
        raise ValueError(f"Unknown tab: {tab}")

    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            driver.get(url)
            _wait_for_document_ready(driver)
            WebDriverWait(driver, PAGE_LOAD_WAIT_SECONDS).until(
                lambda d, lid=loan_id: f"/loans/{lid}" in (d.current_url or "")
            )
            if tab == "payment-history":
                open_payment_history_tab(driver, delay_seconds=delay_seconds)
            else:
                open_loan_modification_tab(driver, loan_id, delay_seconds=delay_seconds)
            return
        except (TimeoutException, WebDriverException) as exc:
            last_exc = exc
            logger.warning(
                "Navigate loan %s %s attempt %s/%s failed: %s",
                loan_id,
                tab,
                attempt,
                max_attempts,
                exc,
            )
            if attempt < max_attempts:
                step_delay(delay_seconds or 1.0)
    raise TimeoutException(
        f"Navigate to loan {loan_id} {tab} tab failed after {max_attempts} attempts: "
        f"{last_exc}"
    ) from last_exc


APPLY_DISCOUNT_SELECTORS = (
    (By.CSS_SELECTOR, 'a[data-reveal-id="modal-apply-discount"]'),
    (By.CSS_SELECTOR, "a.orange-btn[href*='apply_discounts']"),
    (By.PARTIAL_LINK_TEXT, "Apply Discount"),
    (By.XPATH, "//a[contains(text(), 'Apply Discount')]"),
    (By.XPATH, "//a[@data-reveal-id='modal-apply-discount']"),
)


def login(
    driver: webdriver.Chrome,
    username: str,
    password: str,
    delay_seconds: float = 0,
) -> WebDriverWait:
    wait = wait_for(driver, 45)
    driver.get(SIGN_IN_URL)
    step_delay(delay_seconds)
    email_input = wait.until(EC.presence_of_element_located((By.ID, "user_email")))
    password_input = driver.find_element(By.ID, "user_password")
    email_input.clear()
    email_input.send_keys(username)
    password_input.clear()
    password_input.send_keys(password)
    driver.find_element(By.CSS_SELECTOR, "form#new_user input[type='submit']").click()
    wait.until(lambda d: "/users/sign_in" not in (d.current_url or "").lower())
    _dismiss_dealer_prompt_if_present(driver)
    return wait_for(driver)


def _dismiss_dealer_prompt_if_present(driver: webdriver.Chrome) -> None:
    try:
        link = WebDriverWait(driver, 3).until(
            EC.element_to_be_clickable((By.PARTIAL_LINK_TEXT, "DEALER"))
        )
        link.click()
    except Exception:
        pass


def loan_url(loan_id: str) -> str:
    return (
        f"https://www.privatecompany2.example.com/dealers/{DEALER_SLUG}/loans/{loan_id}"
        f"#loan-modification"
    )


def payment_history_url(loan_id: str) -> str:
    return (
        f"https://www.privatecompany2.example.com/dealers/{DEALER_SLUG}/loans/{loan_id}"
        f"#payment-history"
    )


def format_discount_amount(amount: str) -> str:
    return f"{parse_amount(amount):.2f}"


UNOBSCURED_WAIT_SECONDS = 6.0
_ON_TOP_JS = (
    "var e=arguments[0]; var r=e.getBoundingClientRect();"
    "var t=document.elementFromPoint(r.left + r.width/2, r.top + r.height/2);"
    "return !!t && (t===e || e.contains(t));"
)


def _click_when_unobscured(driver: webdriver.Chrome, element, label: str = "", timeout: float = UNOBSCURED_WAIT_SECONDS) -> str:
    """2026-10-27 (loan <LOAN_ID>): PrivateCompany2's Reveal backdrop (div.reveal-modal-bg) can sit on top of a button for a moment while a
    dialog opens/closes, and the click lands on the backdrop. Wait until the button is the top element at its centre, then
    click it; if it is still covered after `timeout` s, click it with JavaScript (same single click, no second press).
    Returns 'click' or 'js'."""
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
    end = time.time() + timeout
    while time.time() < end:
        try:
            if driver.execute_script(_ON_TOP_JS, element):
                element.click()
                return "click"
        except ElementClickInterceptedException:
            pass
        time.sleep(0.25)
    logger.warning("%s still covered after %.0f s (PrivateCompany2 backdrop) - clicking it with JavaScript", label or "button", timeout)
    driver.execute_script("arguments[0].click();", element)
    return "js"


class ConfirmNotRegistered(Exception):
    """PrivateCompany2's 'Are you sure?' box stayed open after Okay: the Save was never sent."""


def _confirm_dialog_open(driver: webdriver.Chrome) -> bool:
    for el in driver.find_elements(By.ID, "modal-confirm-dialog"):
        try:
            if el.is_displayed():
                return True
        except WebDriverException:
            continue
    return False


def _wait_confirm_closed(driver: webdriver.Chrome, timeout: float = CONFIRM_CLOSE_WAIT_SECONDS) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not _confirm_dialog_open(driver):
            return True
        time.sleep(0.25)
    return not _confirm_dialog_open(driver)


def accept_confirmation(driver: webdriver.Chrome, timeout: int = 10) -> None:
    wait = WebDriverWait(driver, timeout)
    confirm_modal = wait.until(EC.visibility_of_element_located((By.ID, "modal-confirm-dialog")))
    okay_button = confirm_modal.find_element(
        By.CSS_SELECTOR, "#modal-confirm-dialog a.button-style.orange.yes"
    )
    _click_when_unobscured(driver, okay_button, "confirm 'Yes'")
    # 2026-11-25 (<QUOTE_IDS>): the box stayed open 30 s after Okay and nothing reached
    # PrivateCompany2. PrivateCompany2 closes this box when it sends the Save, so an open box = not sent.
    if _wait_confirm_closed(driver):
        return
    logger.warning("Confirm box still open after Okay - the Save was not sent; clicking Okay once more")
    for okay_button in driver.find_elements(
        By.CSS_SELECTOR, "#modal-confirm-dialog a.button-style.orange.yes"
    ):
        try:
            if okay_button.is_displayed():
                _click_when_unobscured(driver, okay_button, "confirm 'Yes' (2nd)")
                break
        except WebDriverException:
            continue
    if not _wait_confirm_closed(driver):
        raise ConfirmNotRegistered(
            "PrivateCompany2's 'Are you sure?' box would not close after Okay twice - the Save was not sent"
        )


def open_apply_discount_modal(
    driver: webdriver.Chrome, delay_seconds: float = 0, loan_id: str = ""
) -> None:
    per_selector = max(5, APPLY_DISCOUNT_WAIT_SECONDS // len(APPLY_DISCOUNT_SELECTORS))
    apply_link = None
    last_err: Exception | None = None
    for selector_type, selector_value in APPLY_DISCOUNT_SELECTORS:
        try:
            apply_link = WebDriverWait(driver, per_selector).until(
                EC.element_to_be_clickable((selector_type, selector_value))
            )
            if apply_link.is_displayed():
                break
        except TimeoutException as exc:
            last_err = exc
            apply_link = None
    if not apply_link:
        raise TimeoutException(
            f"Timed out waiting for Apply Discount link (loan {loan_id or 'unknown'}): "
            f"{last_err}"
        )
    logger.info(
        "Loan %s — clicking Apply Discount (found %s)",
        loan_id or "unknown",
        apply_link.get_attribute("href") or apply_link.text,
    )
    _click_when_unobscured(driver, apply_link, "Apply Discount")
    step_delay(delay_seconds)
    modal_wait = wait_for(driver, APPLY_DISCOUNT_WAIT_SECONDS)
    try:
        modal_wait.until(
            EC.visibility_of_element_located((By.ID, "modal-apply-discount"))
        )
        modal_wait.until(
            EC.presence_of_element_located(
                (
                    By.CSS_SELECTOR,
                    "#modal-apply-discount .apply-discount-content, "
                    "#loan_dealer_discount_discount_amount",
                )
            )
        )
    except TimeoutException as exc:
        raise TimeoutException(
            f"Timed out waiting for Apply Discount modal content (loan {loan_id or 'unknown'})"
        ) from exc


def select_discount_as_payment(driver: webdriver.Chrome, delay_seconds: float = 0) -> None:
    """Select 'As a Payment' in the apply-discount modal (handles 4-option layouts)."""
    wait = wait_for(driver, APPLY_DISCOUNT_WAIT_SECONDS)
    modal = wait.until(EC.visibility_of_element_located((By.ID, "modal-apply-discount")))
    payment_radio_id = "loan_dealer_discount_discount_type_payment"

    def _payment_radio_selected() -> bool:
        try:
            return modal.find_element(By.ID, payment_radio_id).is_selected()
        except Exception:
            return False

    if _payment_radio_selected():
        logger.info("'As a Payment' already selected")
        step_delay(delay_seconds)
        return

    payment_radio = None
    try:
        payment_radio = modal.find_element(By.ID, payment_radio_id)
    except Exception:
        try:
            payment_radio = modal.find_element(
                By.CSS_SELECTOR,
                "input[name='loan_dealer_discount[discount_type]'][value='payment']",
            )
        except Exception:
            pass

    click_targets = [
        (By.ID, payment_radio_id),
        (By.CSS_SELECTOR, f"label[for='{payment_radio_id}']"),
        (By.ID, "payment-label"),
        (By.ID, "payment_checkbox"),
        (By.XPATH, ".//span[@id='payment_checkbox']"),
        (
            By.XPATH,
            ".//label[.//span[contains(@class, 'label-text') and "
            "translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') = "
            "'as a payment']]",
        ),
    ]
    for by, sel in click_targets:
        try:
            target = modal.find_element(by, sel)
            if not target.is_displayed():
                continue
            logger.info("Clicking 'As a Payment' via %s", sel)
            _click_element(driver, target)
            step_delay(0.25)
            if _payment_radio_selected():
                logger.info("'As a Payment' selected successfully")
                step_delay(delay_seconds)
                return
        except Exception:
            continue

    if payment_radio:
        logger.info("Using JavaScript fallback to select 'As a Payment' radio")
        driver.execute_script(
            """
            const radio = arguments[0];
            radio.checked = true;
            radio.dispatchEvent(new Event('input', { bubbles: true }));
            radio.dispatchEvent(new Event('change', { bubbles: true }));
            radio.dispatchEvent(new Event('click', { bubbles: true }));
            """,
            payment_radio,
        )
        step_delay(0.25)
        if _payment_radio_selected():
            logger.info("'As a Payment' selected via JavaScript")
            step_delay(delay_seconds)
            return

    raise TimeoutException("Could not select 'As a Payment' in Apply Discount modal")


def fill_discount_amount(
    driver: webdriver.Chrome, amount: str, delay_seconds: float = 0
) -> None:
    wait = wait_for(driver)
    formatted_amount = format_discount_amount(amount)
    amount_input = wait.until(
        EC.visibility_of_element_located((By.ID, "loan_dealer_discount_discount_amount"))
    )
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", amount_input)
    driver.execute_script(
        """
        const input = arguments[0];
        const value = arguments[1];
        input.value = value;
        input.classList.remove('invalid');
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
        input.dispatchEvent(new Event('blur', { bubbles: true }));
        """,
        amount_input,
        formatted_amount,
    )
    step_delay(delay_seconds or POST_ACTION_PAUSE_SECONDS)


def _apply_discount_processing_finished(driver: webdriver.Chrome) -> bool:
    selector = "#modal-apply-discount .apply-discount-content.processing"
    for element in driver.find_elements(By.CSS_SELECTOR, selector):
        try:
            if element.is_displayed():
                return False
        except WebDriverException:
            continue
    return True


# 2026-11-25 (loans <LOAN_IDS> on 11/24): picking 'As a Payment' fires two
# background change_discount PATCHes and the amount blur fires a third. PrivateCompany2 removes the
# .processing overlay when the FIRST one finishes, so Save could go out while PrivateCompany2's
# server-side discount draft was still stale; PrivateCompany2 then refused it inside the AJAX modal
# and nothing was created. Wait until jQuery has no requests in flight (twice in a row).
PRIVATECOMPANY2_IDLE_WAIT_SECONDS = 20.0
_PRIVATECOMPANY2_IDLE_JS = "return (window.jQuery && typeof jQuery.active === 'number') ? jQuery.active : 0;"


class PrivateCompany2Refused(Exception):
    """PrivateCompany2 showed an explicit error in the Apply Discount modal after Save."""


def wait_for_privatecompany2_idle(
    driver: webdriver.Chrome, timeout: float = PRIVATECOMPANY2_IDLE_WAIT_SECONDS
) -> bool:
    """True once PrivateCompany2 has no background requests and no processing overlay."""
    end = time.time() + timeout
    quiet = 0
    while time.time() < end:
        try:
            busy = int(driver.execute_script(_PRIVATECOMPANY2_IDLE_JS) or 0)
        except (TypeError, ValueError):
            busy = 0
        if busy == 0 and _apply_discount_processing_finished(driver):
            quiet += 1
            if quiet >= 2:
                return True
        else:
            quiet = 0
        time.sleep(0.25)
    logger.warning("PrivateCompany2 still busy after %.0f s (background requests in flight)", timeout)
    return False


def _discount_form_state(driver: webdriver.Chrome) -> tuple[str, bool]:
    """(amount field value, 'As a Payment' selected) inside the open modal."""
    value = ""
    selected = False
    fields = driver.find_elements(
        By.CSS_SELECTOR, "#modal-apply-discount #loan_dealer_discount_discount_amount"
    )
    shown = []
    for el in fields:
        try:
            if el.is_displayed():
                shown.append(el)
        except WebDriverException:
            continue
    for el in shown or fields:  # prefer the visible form over a leftover hidden copy
        value = (el.get_attribute("value") or "").strip()
        if shown:
            break
    for el in driver.find_elements(
        By.CSS_SELECTOR, "#modal-apply-discount #loan_dealer_discount_discount_type_payment"
    ):
        try:
            selected = selected or el.is_selected()
        except WebDriverException:
            continue
    return value, selected


def _form_amount_matches(value: str, amount: str) -> bool:
    try:
        return abs(parse_amount(value) - parse_amount(amount)) < 0.005
    except (TypeError, ValueError):
        return False


def ensure_discount_form_ready(
    driver: webdriver.Chrome,
    amount: str,
    delay_seconds: float = 0,
    loan_id: str = "",
) -> None:
    """Before Save: PrivateCompany2 idle, amount still ours, 'As a Payment' still picked.

    One re-fill is allowed. Raises TimeoutException (nothing submitted) otherwise.
    """
    for check in (1, 2):
        if not wait_for_privatecompany2_idle(driver):
            raise TimeoutException(
                f"PrivateCompany2 still busy before Save (loan {loan_id or 'unknown'}); not submitted"
            )
        value, selected = _discount_form_state(driver)
        if _form_amount_matches(value, amount) and selected:
            return
        logger.warning(
            "Loan %s — form changed before Save (amount field %r, As a Payment %s); %s",
            loan_id or "unknown",
            value,
            "on" if selected else "off",
            "re-entering once" if check == 1 else "giving up",
        )
        if check == 1:
            if not selected:
                select_discount_as_payment(driver, delay_seconds)
                wait_for_privatecompany2_idle(driver)
            fill_discount_amount(driver, amount, delay_seconds)
    raise TimeoutException(
        f"Amount/As a Payment would not stay set before Save (loan {loan_id or 'unknown'}); "
        "not submitted"
    )


_REFUSAL_SELECTORS = (
    "#modal-apply-discount #error_explanation",
    "#modal-apply-discount .alert-box",
    "#modal-apply-discount small.error",
    "#modal-apply-discount span.error",
    "#modal-apply-discount label.error",
    "#modal-apply-discount div.error",
    "#modal-apply-discount p.error",
    "#modal-apply-discount ul.errors",
    "#modal-apply-discount .field_with_errors",
)


def read_apply_discount_refusal(driver: webdriver.Chrome) -> str:
    """Visible error text PrivateCompany2 rendered inside the Apply Discount modal ('' if none)."""
    seen: list[str] = []
    for sel in _REFUSAL_SELECTORS:
        for el in driver.find_elements(By.CSS_SELECTOR, sel):
            try:
                if not el.is_displayed():
                    continue
                text = " ".join((el.text or "").split())
            except WebDriverException:
                continue
            if text and text not in seen:
                seen.append(text)
    return "; ".join(seen)[:500]


def _modal_text(driver: webdriver.Chrome) -> str:
    parts = []
    for sel in ("#modal-apply-discount", "#modal-flash-messages", "#modal-confirm-dialog"):
        for el in driver.find_elements(By.CSS_SELECTOR, sel):
            try:
                shown = el.is_displayed()
                text = (el.get_attribute("innerText") or "").strip()
            except WebDriverException:
                continue
            parts.append(f"--- {sel} (visible={shown})\n{text}")
    return "\n".join(parts)


# loan_id -> list of in-memory captures from the moments after each Save (written to disk
# only when the submit could not be verified).
_PENDING_EVIDENCE: dict[str, list[dict]] = {}


def _capture_after_save(driver, loan_id: str, attempt: int, refusal: str, flash: str) -> None:
    entry = {
        "attempt": attempt,
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "url": "",
        "refusal": refusal,
        "flash": flash,
        "modal_text": "",
        "png": b"",
    }
    try:
        entry["url"] = driver.current_url or ""
        entry["modal_text"] = _modal_text(driver)
        entry["png"] = driver.get_screenshot_as_png() or b""
    except Exception:  # evidence is best-effort, never breaks a run
        pass
    _PENDING_EVIDENCE.setdefault(str(loan_id), []).append(entry)


def _evidence_dir(log: logging.Logger) -> Path:
    for handler in list(log.handlers) + list(logging.getLogger(__name__).handlers):
        name = getattr(handler, "baseFilename", "")
        if name:
            return Path(name).parent / "evidence"
    return BASE_DIR / "runs" / "evidence"


def save_unverified_evidence(
    driver, loan_id: str, log: logging.Logger, reason: str
) -> Path | None:
    """Write the after-Save captures + a screenshot of the Loan Modification tab now."""
    captures = _PENDING_EVIDENCE.pop(str(loan_id), [])
    if not captures:
        return None  # nothing was submitted in this browser, nothing to show
    try:
        out = _evidence_dir(log)
        out.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%H%M%S")
        lines = [f"Loan {loan_id} - not verified: {reason}", ""]
        for cap in captures:
            png_name = ""
            if cap.get("png"):
                png_name = f"loan_{loan_id}_{stamp}_after_save_{cap['attempt']}.png"
                (out / png_name).write_bytes(cap["png"])
            lines += [
                f"== After Save, attempt {cap['attempt']} at {cap['time']}",
                f"url: {cap['url']}",
                f"PrivateCompany2 refusal text: {cap['refusal'] or '(none)'}",
                f"flash: {cap['flash'] or '(none)'}",
                f"screenshot: {png_name or '(none)'}",
                cap.get("modal_text") or "(no modal text)",
                "",
            ]
        try:
            now_png = f"loan_{loan_id}_{stamp}_final.png"
            (out / now_png).write_bytes(driver.get_screenshot_as_png() or b"")
            lines.append(f"final screenshot: {now_png}")
        except Exception:
            pass
        path = out / f"loan_{loan_id}_{stamp}.txt"
        path.write_text("\n".join(lines), encoding="utf-8")
        log.warning("Loan %s — evidence saved: %s", loan_id, path)
        return path
    except Exception as exc:  # noqa: BLE001
        log.warning("Loan %s — could not save evidence: %s", loan_id, exc)
        return None


def submit_apply_discount(driver: webdriver.Chrome, delay_seconds: float = 0) -> None:
    wait = wait_for(driver)
    wait.until(_apply_discount_processing_finished)
    save_button = wait.until(
        EC.element_to_be_clickable(
            (By.CSS_SELECTOR, '#modal-apply-discount input[type="submit"][value="Save"]')
        )
    )
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", save_button)
    try:
        save_button.click()
    except ElementClickInterceptedException:
        # PrivateCompany2 can re-apply its processing overlay or leave div.columns.large-4
        # covering Save between Selenium's clickable check and the click.
        logger.warning("Save click intercepted by PrivateCompany2 overlay; waiting and clicking unobscured")
        wait.until(_apply_discount_processing_finished)
        save_button = wait.until(
            EC.element_to_be_clickable(
                (
                    By.CSS_SELECTOR,
                    '#modal-apply-discount input[type="submit"][value="Save"]',
                )
            )
        )
        _click_when_unobscured(driver, save_button, "Save")
    step_delay(delay_seconds)


def close_visible_modals(driver: webdriver.Chrome, delay_seconds: float = 0) -> None:
    for button in driver.find_elements(By.CSS_SELECTOR, ".reveal-modal.open .close-reveal-modal"):
        try:
            if button.is_displayed():
                button.click()
        except Exception:
            continue
    step_delay(delay_seconds)


def read_flash_message(driver: webdriver.Chrome) -> str:
    wait = WebDriverWait(driver, FLASH_MESSAGE_WAIT_SECONDS)
    try:
        modal = wait.until(EC.visibility_of_element_located((By.ID, "modal-flash-messages")))
        notice = modal.find_element(By.CSS_SELECTOR, "p.notice span")
        return (notice.get_attribute("textContent") or notice.text or "").strip()
    except Exception:
        return ""


def today_processed_date_prefix() -> str:
    """Local PC calendar day, formatted like PrivateCompany2 portal dates (August 06, 2026)."""
    return datetime.now().strftime("%B %d, %Y")


def _date_prefix_variants(prefix: str | None = None) -> set[str]:
    """Match portal dates with zero-padded or unpadded day (August 06 / August 6)."""
    prefix = prefix or today_processed_date_prefix()
    variants = {prefix}
    try:
        dt = datetime.strptime(prefix, "%B %d, %Y")
        variants.add(dt.strftime("%B %d, %Y"))
        variants.add(dt.strftime("%B %#d, %Y") if sys.platform == "win32" else dt.strftime("%B %-d, %Y"))
    except ValueError:
        pass
    # Also strip leading zero on day manually for cross-platform safety.
    parts = prefix.split(" ", 1)
    if len(parts) == 2 and parts[1][:1] == "0":
        variants.add(f"{parts[0]} {parts[1][1:]}")
    return {v for v in variants if v}


def _cell_date_matches_today(cell_text: str, today_variants: set[str] | None = None) -> bool:
    text = (cell_text or "").replace("\r\n", "\n").strip()
    if not text:
        return False
    # Requested Date cell is "August 06, 2026 16:19\nStaff User" — use first line.
    first_line = text.split("\n", 1)[0].strip()
    variants = today_variants or _date_prefix_variants()
    return any(first_line.startswith(v) or v in first_line for v in variants)


def _today_payment_history_date_prefixes() -> set[str]:
    """Calendar-day prefixes for Payment History dates (Aug 10, 2026 at …)."""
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


def _extract_payment_history_rows(driver: webdriver.Chrome) -> list[dict[str, str]]:
    rows = driver.find_elements(
        By.CSS_SELECTOR,
        "fieldset.payment-history table.transaction-table tbody tr",
    )
    parsed: list[dict[str, str]] = []
    for row in rows:
        class_attr = (row.get_attribute("class") or "").strip()
        if "payment-details" in class_attr.split():
            continue
        cells = row.find_elements(By.TAG_NAME, "td")
        if len(cells) < 5:
            continue
        payment_date = (
            cells[0].get_attribute("textContent") or cells[0].text or ""
        ).strip()
        if not payment_date:
            continue
        parsed.append(
            {
                "payment_date": payment_date,
                "amount": (cells[1].text or "").strip(),
                "payment_method": (cells[2].text or "").strip(),
                "type": (cells[3].text or "").strip(),
                "status": (cells[4].text or "").strip(),
            }
        )
    return parsed


def _format_payment_history_skip_message(row: dict[str, str]) -> str:
    return (
        "Payment already on file today — skipped Mail In apply. "
        f"Payment Method: {row.get('payment_method', '')} | "
        f"Status: {row.get('status', '')} | "
        f"Type: {row.get('type', '')} | "
        f"Date: {row.get('payment_date', '')} | "
        f"Amount: {row.get('amount', '')}"
    )


# v1.2.13 (2026-10-26, PrivateCompany2 Mail-In chain step): Payment History statuses that count as a DECLINE.
# Matched on the first word of the Status cell, case-insensitive ("Declined", "Declined - NSF", "Failed").
PAYMENT_HISTORY_DECLINE_STATUSES = frozenset({"declined", "decline", "failed", "failure"})


def is_payment_history_decline(status: str | None) -> bool:
    text = (status or "").strip().lower()
    if not text:
        return False
    first = text.split()[0].strip(" -:,.;()")
    return first in PAYMENT_HISTORY_DECLINE_STATUSES


def scan_payment_history(
    driver: webdriver.Chrome,
    delay_seconds: float = 0,
    ignore_same_day_declined: bool = False,
) -> dict[str, object]:
    """
    Inspect Payment History before loan mod apply.

    Returns outcome:
      - empty: no payment rows on file
      - blocked_today: same-day payment exists (Approved or Pending)
      - ok_to_apply: historical payments exist, none dated today

    ignore_same_day_declined (default OFF; only the PC2 chain's PrivateCompany2 Mail-In step turns it on):
      - a row dated today whose Status is a decline (Declined / Failed) does NOT block;
        any other status today (Approved, Pending, Processed, blank, anything else) still blocks;
      - a history made ONLY of declines still counts as no history (outcome empty, declines_only).
    """
    wait = wait_for(driver, 20)
    try:
        wait.until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, "fieldset.payment-history table.transaction-table tbody")
            )
        )
    except TimeoutException as exc:
        raise TimeoutException(
            "Timed out waiting for Payment History table tbody"
        ) from exc
    step_delay(delay_seconds)
    rows = _extract_payment_history_rows(driver)
    return classify_payment_history_rows(rows, ignore_same_day_declined)


def classify_payment_history_rows(
    rows: list[dict[str, str]], ignore_same_day_declined: bool = False
) -> dict[str, object]:
    """Pure decision on already-read Payment History rows (see scan_payment_history)."""
    if not rows:
        return {"outcome": "empty"}

    ignored_today = 0
    if ignore_same_day_declined:
        if all(is_payment_history_decline(row.get("status")) for row in rows):
            return {"outcome": "empty", "declines_only": True, "declined_rows": len(rows)}
    today_rows = [
        row for row in rows if _payment_history_date_matches_today(row["payment_date"])
    ]
    if ignore_same_day_declined:
        kept = [row for row in today_rows if not is_payment_history_decline(row.get("status"))]
        ignored_today = len(today_rows) - len(kept)
        today_rows = kept
    if today_rows:
        today_rows.sort(
            key=lambda row: _parse_payment_history_datetime(row["payment_date"])
            or datetime.max
        )
        return {"outcome": "blocked_today", "row": today_rows[0], "ignored_declined_today": ignored_today}

    return {"outcome": "ok_to_apply", "ignored_declined_today": ignored_today}


def find_processed_payment_today(
    driver: webdriver.Chrome, delay_seconds: float = 0
) -> dict[str, str] | None:
    """
    Fail-safe: any Payment row with Status Processed dated today (local PC date).
    Ignores Reverted. Does not require amount to match the CSV.
    """
    wait = wait_for(driver, 20)
    today_prefix = today_processed_date_prefix()
    today_variants = _date_prefix_variants(today_prefix)
    try:
        wait.until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, "#loan-modification table.loan-dealer-discounts tbody")
            )
        )
    except TimeoutException:
        return None
    step_delay(delay_seconds)
    rows = driver.find_elements(
        By.CSS_SELECTOR, "#loan-modification table.loan-dealer-discounts tbody tr"
    )
    for row in rows:
        cells = row.find_elements(By.TAG_NAME, "td")
        if len(cells) < 8:
            continue
        request_type = (cells[0].text or "").strip()
        if request_type.lower() != "payment":
            continue
        # Processed = success label; Reverted = alert — ignore alert.
        success_labels = row.find_elements(By.CSS_SELECTOR, "span.label.round.success")
        is_processed = any(
            "processed" in (label.text or "").strip().lower() for label in success_labels
        )
        if not is_processed:
            continue
        request_date = (cells[1].text or "").strip()
        discount = (cells[3].text or "").strip()
        processed_date = (cells[6].text or "").strip()
        # Prefer Processed Date; fall back to Requested Date when Processed Date blank.
        date_source = processed_date if processed_date else request_date
        if not _cell_date_matches_today(date_source, today_variants):
            continue
        data_id = (row.get_attribute("data-id") or "").strip()
        return {
            "amount": discount,
            "processed_date": processed_date or request_date.split("\n", 1)[0].strip(),
            "request_date": request_date.split("\n", 1)[0].strip(),
            "data_id": data_id,
            "today_prefix": today_prefix,
        }
    return None


def find_any_payment_row_today(driver: webdriver.Chrome) -> dict[str, str] | None:
    """Any Loan Modification 'Payment' row requested/processed today, whatever its status.

    Used only to block a second submission: a row in any state means attempt 1 landed.
    """
    today_variants = _date_prefix_variants(today_processed_date_prefix())
    rows = driver.find_elements(
        By.CSS_SELECTOR, "#loan-modification table.loan-dealer-discounts tbody tr"
    )
    for row in rows:
        cells = [(c.text or "").strip() for c in row.find_elements(By.TAG_NAME, "td")]
        if len(cells) < 8 or cells[0].lower() != "payment":
            continue
        if not (
            _cell_date_matches_today(cells[1], today_variants)
            or _cell_date_matches_today(cells[6], today_variants)
        ):
            continue
        return {"amount": cells[3], "status": cells[7] or "(blank)"}
    return None


def verify_processed_discount_row(
    driver: webdriver.Chrome, amount: str, delay_seconds: float = 0
) -> tuple[bool, str]:
    """After page reload, confirm success only via a Processed status label."""
    wait = wait_for(driver, 20)
    target_amount = format_discount_amount(amount)
    today_prefix = today_processed_date_prefix()
    today_variants = _date_prefix_variants(today_prefix)
    wait.until(
        EC.presence_of_element_located(
            (By.CSS_SELECTOR, "#loan-modification table.loan-dealer-discounts tbody")
        )
    )
    step_delay(delay_seconds)
    rows = driver.find_elements(
        By.CSS_SELECTOR, "#loan-modification table.loan-dealer-discounts tbody tr"
    )
    for row in rows:
        cells = [c.text.strip() for c in row.find_elements(By.TAG_NAME, "td")]
        if not cells:
            continue
        labels = row.find_elements(By.CSS_SELECTOR, "span.label.round.success")
        is_processed = any("processed" in (label.text or "").lower() for label in labels)
        if not is_processed:
            continue
        row_text = " ".join(cells)
        amount_ok = (
            target_amount in row_text.replace(",", "")
            or f"${target_amount}" in row_text
            or target_amount in row_text
        )
        if not amount_ok:
            continue
        # Prefer a same-day Processed row when verifying today's apply.
        if len(cells) >= 7 and not (
            _cell_date_matches_today(cells[6], today_variants)
            or _cell_date_matches_today(cells[1], today_variants)
        ):
            continue
        return True, (
            f"Confirmed after reload: ${target_amount} shows Processed on {today_prefix}"
        )
    return False, (
        f"After reload, no Processed row found for ${target_amount} dated {today_prefix}"
    )


def _processed_amount_matches(existing: dict[str, str], amount: str) -> bool:
    """Compare a Processed-row amount to the requested amount."""
    try:
        return abs(parse_amount(existing.get("amount", "")) - parse_amount(amount)) < 0.005
    except (TypeError, ValueError):
        return False


def _submit_discount_attempt(
    driver: webdriver.Chrome,
    loan_id: str,
    amount: str,
    log: logging.Logger,
    delay_seconds: float,
    attempt: int,
) -> str:
    """Submit one Apply Discount attempt and return the portal flash text."""
    log.info(
        "Loan %s — submission attempt %s/%s: opening Apply Discount modal",
        loan_id,
        attempt,
        SUBMISSION_MAX_ATTEMPTS,
    )
    open_apply_discount_modal(driver, delay_seconds, loan_id=loan_id)
    log.info("Loan %s — Apply Discount modal open", loan_id)
    select_discount_as_payment(driver, delay_seconds)
    # Let the 'As a Payment' background updates finish BEFORE entering the amount, then
    # confirm PrivateCompany2 is idle and the form still says our amount before Save.
    wait_for_privatecompany2_idle(driver)
    fill_discount_amount(driver, amount, delay_seconds)
    ensure_discount_form_ready(driver, amount, delay_seconds, loan_id=loan_id)
    log.info(
        "Loan %s — submission attempt %s/%s: saving $%s",
        loan_id,
        attempt,
        SUBMISSION_MAX_ATTEMPTS,
        format_discount_amount(amount),
    )
    try:
        submit_apply_discount(driver, delay_seconds)
    except TimeoutException:
        # Save button never became clickable: nothing was submitted.
        raise
    except WebDriverException as exc:
        # Browser/session died around the Save click: PrivateCompany2 may have the discount.
        raise DiscountSavedNotVerified(f"browser failed during Save: {exc}") from exc
    try:
        return _after_save(driver, loan_id, log, delay_seconds, attempt)
    except (DiscountSavedNotVerified, PrivateCompany2Refused, ConfirmNotRegistered):
        raise
    except Exception as exc:
        raise DiscountSavedNotVerified(f"browser failed after Save: {exc}") from exc


def _after_save(
    driver: webdriver.Chrome,
    loan_id: str,
    log: logging.Logger,
    delay_seconds: float,
    attempt: int,
) -> str:
    """Confirmation + flash handling after Save was clicked."""
    try:
        accept_confirmation(driver)
        log.info(
            "Loan %s — submission attempt %s/%s: confirmation accepted",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
        )
    except ConfirmNotRegistered as exc:
        log.error(
            "Loan %s — submission attempt %s/%s: %s",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
            exc,
        )
        _capture_after_save(driver, loan_id, attempt, "", "")
        close_visible_modals(driver, delay_seconds)
        raise
    except TimeoutException:
        log.warning(
            "Loan %s — submission attempt %s/%s: no confirmation dialog appeared",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
        )
    except Exception as exc:
        log.warning(
            "Loan %s — submission attempt %s/%s: confirmation failed: %s",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
            exc,
        )

    # The form is data-remote (AJAX): PrivateCompany2's answer to Save arrives in the background and a
    # refusal is drawn inside #modal-apply-discount, not in the flash modal. Read it first.
    wait_for_privatecompany2_idle(driver)
    refusal = read_apply_discount_refusal(driver)
    flash = "" if refusal else read_flash_message(driver)
    _capture_after_save(driver, loan_id, attempt, refusal, flash)
    if refusal:
        log.error(
            "Loan %s — submission attempt %s/%s: PrivateCompany2 refused the Save: %s",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
            refusal,
        )
        close_visible_modals(driver, delay_seconds)
        raise PrivateCompany2Refused(refusal)
    if flash:
        log.info(
            "Loan %s — submission attempt %s/%s portal message: %s",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
            flash,
        )
    else:
        log.warning(
            "Loan %s — submission attempt %s/%s returned no portal message",
            loan_id,
            attempt,
            SUBMISSION_MAX_ATTEMPTS,
        )
    close_visible_modals(driver, delay_seconds)
    return flash


def _verify_submission_with_reloads(
    driver: webdriver.Chrome,
    loan_id: str,
    amount: str,
    log: logging.Logger,
    delay_seconds: float,
) -> tuple[bool, str]:
    """Give PrivateCompany2 a bounded window to expose the newly Processed row."""
    verify_message = ""
    for verify_attempt in range(1, SUBMISSION_VERIFY_ATTEMPTS + 1):
        navigate_to_loan_tab(driver, loan_id, "loan-modification", delay_seconds)
        verified, verify_message = verify_processed_discount_row(
            driver, amount, delay_seconds
        )
        if verified:
            log.info(
                "Loan %s — verification %s/%s succeeded",
                loan_id,
                verify_attempt,
                SUBMISSION_VERIFY_ATTEMPTS,
            )
            return True, verify_message
        log.warning(
            "Loan %s — verification %s/%s did not find the Processed row",
            loan_id,
            verify_attempt,
            SUBMISSION_VERIFY_ATTEMPTS,
        )
        if verify_attempt < SUBMISSION_VERIFY_ATTEMPTS:
            step_delay(SUBMISSION_VERIFY_PAUSE_SECONDS)
    return False, verify_message


def apply_discount_with_retry(
    driver: webdriver.Chrome,
    loan_id: str,
    amount: str,
    log: logging.Logger,
    delay_seconds: float = 0,
) -> tuple[str, str]:
    """Apply once, then retry once only when duplicate checks prove it safe.

    Raises DiscountSavedNotVerified if the browser fails after Save was clicked
    (no resubmission is ever attempted in that case).
    """
    last_verify_message = ""
    _PENDING_EVIDENCE.pop(str(loan_id), None)
    for attempt in range(1, SUBMISSION_MAX_ATTEMPTS + 1):
        try:
            flash = _submit_discount_attempt(
                driver, loan_id, amount, log, delay_seconds, attempt
            )
        except PrivateCompany2Refused as exc:
            save_unverified_evidence(driver, loan_id, log, f"PrivateCompany2 refused: {exc}")
            return (
                "error",
                f"PrivateCompany2 refused the Save: {exc}. Not retried - nothing was posted.",
            )
        except ConfirmNotRegistered as exc:
            save_unverified_evidence(driver, loan_id, log, str(exc))
            return "error", f"{exc}. Not retried - nothing was posted."
        try:
            verified, last_verify_message = _verify_submission_with_reloads(
                driver, loan_id, amount, log, delay_seconds
            )
        except Exception as exc:
            save_unverified_evidence(driver, loan_id, log, f"verification failed: {exc}")
            raise DiscountSavedNotVerified(
                f"verification failed after Save: {exc}"
            ) from exc
        if verified:
            _PENDING_EVIDENCE.pop(str(loan_id), None)
            return "success", last_verify_message
        save_unverified_evidence(
            driver, loan_id, log, f"attempt {attempt}: {last_verify_message}"
        )

        if flash:
            flash_status = classify_modification_result(flash)
            if flash_status == "success":
                # Preserve the portal's explicit success response and never risk
                # resubmitting while its Processed row may still be delayed.
                return "success", flash
            log.error(
                "Loan %s - explicit portal rejection; submission will not be retried",
                loan_id,
            )
            return "error", flash

        if attempt >= SUBMISSION_MAX_ATTEMPTS:
            break

        # Re-check immediately before a second submission. Any Processed payment
        # appearing today blocks the retry, even when same-day override is enabled.
        try:
            existing = find_processed_payment_today(driver, delay_seconds)
        except Exception as exc:
            raise DiscountSavedNotVerified(
                f"pre-retry check failed after Save: {exc}"
            ) from exc
        if existing:
            if _processed_amount_matches(existing, amount):
                target_amount = format_discount_amount(amount)
                return (
                    "success",
                    f"Confirmed before retry: ${target_amount} shows Processed today",
                )
            existing_amount = existing.get("amount") or "unknown amount"
            return (
                "error",
                "Retry blocked: another Processed payment appeared today "
                f"({existing_amount}); no second submission was made.",
            )
        try:
            landed = find_any_payment_row_today(driver)
        except Exception as exc:
            raise DiscountSavedNotVerified(
                f"pre-retry check failed after Save: {exc}"
            ) from exc
        if landed:
            # Attempt 1 created a row that is not (yet) Processed - never submit again.
            raise DiscountSavedNotVerified(
                f"a Payment row for {landed.get('amount')} shows '{landed.get('status')}' "
                "today but not Processed; second submission blocked"
            )

        log.warning(
            "Loan %s - no Processed row or portal message after attempt 1; "
            "retrying submission once",
            loan_id,
        )

    return "error", last_verify_message or (
        f"No Processed row found for ${format_discount_amount(amount)} after retry"
    )


def verify_saved_discount(
    driver: webdriver.Chrome, loan_id: str, amount: str, delay_seconds: float = 0
) -> tuple[bool, str]:
    """Read-only re-check (fresh browser) for a Save that could not be verified."""
    navigate_to_loan_tab(driver, loan_id, "loan-modification", delay_seconds)
    return verify_processed_discount_row(driver, amount, delay_seconds)


def process_loan_modification(
    driver: webdriver.Chrome,
    loan_id: str,
    amount: str,
    logger: logging.Logger | None = None,
    delay_seconds: float = 0,
    escalation_limit: float = ESCALATION_AMOUNT_LIMIT,
    allow_same_day_apply: bool = False,
    privatecompany2_store: str | None = None,
    allow_over_escalation_limit: bool = False,
    dealer: str | None = None,
    ignore_same_day_declined: bool = False,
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
        "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }

    try:
        parsed = parse_amount(amount)
    except ValueError:
        result["message"] = f"Invalid amount: {amount}"
        return result

    if parsed > DISCOUNT_AMOUNT_LIMIT:
        # PrivateCompany2 hard-caps loan-mod payments at a cap limited price; always enforced (toggle on or off).
        result["status"] = "over_cap"
        result["message"] = (
            f"Skipped - over PrivateCompany2 ${DISCOUNT_AMOUNT_LIMIT:,.0f} payment cap "
            f"(${parsed:,.2f}). Not submitted."
        )
        log.info(
            "Loan %s skipped - $%s exceeds PrivateCompany2 $%s payment cap",
            loan_id,
            parsed,
            DISCOUNT_AMOUNT_LIMIT,
        )
        return result

    if is_escalation_amount(amount, escalation_limit) and allow_over_escalation_limit:
        # Command Center toggle "Allow payments over cap limited price": skips ONLY the escalation
        # gate. The PrivateCompany2 cap limited price above always applies.
        log.info(
            "Loan %s - allow_over_escalation_limit: amount $%s exceeds $%s; processing anyway",
            loan_id,
            parsed,
            escalation_limit,
        )
    elif is_escalation_amount(amount, escalation_limit):
        result["status"] = "escalation_account"
        result["message"] = (
            f"Discount amount ${parsed:,.2f} exceeds ${float(escalation_limit):,.2f} "
            "limit. Skipped — escalation account."
        )
        log.info(
            "Loan %s escalated — amount $%s exceeds $%s",
            loan_id,
            parsed,
            escalation_limit,
        )
        return result

    try:
        log.info(
            "Applying loan modification for loan %s — discount $%s as payment",
            loan_id,
            format_discount_amount(amount),
        )
        log.info(
            "Loan %s — opening Payment History tab",
            loan_id,
        )
        navigate_to_loan_tab(driver, loan_id, "payment-history", delay_seconds)

        ph_scan = scan_payment_history(
            driver, delay_seconds, ignore_same_day_declined=ignore_same_day_declined
        )
        ph_outcome = ph_scan.get("outcome")
        log.info("Loan %s — Payment History scan: %s", loan_id, ph_outcome)
        if ph_scan.get("ignored_declined_today"):
            log.info(
                "Loan %s — ignore_same_day_declined: %s declined row(s) dated today ignored",
                loan_id,
                ph_scan.get("ignored_declined_today"),
            )
        if ph_outcome == "empty":
            result["status"] = "no_first_payment"
            result["message"] = (
                "No first payment has been made for this loan — skipped loan mod apply."
            )
            if ph_scan.get("declines_only"):
                result["message"] = (
                    "Only declined payments on file (no first payment) — skipped loan mod apply."
                )
            log.info("Loan %s no_first_payment — empty Payment History", loan_id)
            return result
        if ph_scan.get("outcome") == "blocked_today":
            if allow_same_day_apply:
                log.info(
                    "Loan %s — allow_same_day_apply: ignoring Payment History same-day block",
                    loan_id,
                )
            else:
                row = ph_scan.get("row") or {}
                result["status"] = "already_applied"
                result["message"] = _format_payment_history_skip_message(row)
                log.info(
                    "Loan %s already_applied — Payment History block: %s",
                    loan_id,
                    result["message"],
                )
                return result

        log.info("Loan %s — opening Loan Modification tab (from Payment History)", loan_id)
        open_loan_modification_tab(driver, loan_id, delay_seconds=delay_seconds)

        # Fail-safe: skip if a Payment is already Processed for today (manual or prior bot).
        log.info("Loan %s — checking for Processed payment today", loan_id)
        existing = find_processed_payment_today(driver, delay_seconds)
        if existing:
            if allow_same_day_apply:
                log.info(
                    "Loan %s — allow_same_day_apply: ignoring Processed payment today",
                    loan_id,
                )
            else:
                amt_txt = existing.get("amount") or "unknown"
                day_txt = existing.get("today_prefix") or today_processed_date_prefix()
                result["status"] = "already_applied"
                result["message"] = (
                    f"Payment already applied today (Processed {amt_txt} on {day_txt}). Skipped."
                )
                log.info(
                    "Loan %s already_applied — Processed %s on %s (data-id=%s)",
                    loan_id,
                    amt_txt,
                    day_txt,
                    existing.get("data_id", ""),
                )
                return result

        status, message = apply_discount_with_retry(
            driver,
            loan_id,
            amount,
            log,
            delay_seconds,
        )
        result["status"] = status
        result["message"] = message
        log.info("Loan %s -> %s (%s)", loan_id, result["status"], result["message"])
        return result
    except DiscountSavedNotVerified as exc:
        result["status"] = "needs_review"
        result["message"] = f"{SAVED_NOT_VERIFIED_NOTE} ({exc})"
        log.error(
            "Loan %s needs_review - Save clicked but not verified; NOT resubmitting: %s",
            loan_id,
            exc,
        )
        return result
    except TimeoutException as exc:
        result["message"] = str(exc) or f"Timed out waiting for page element: {exc}"
        log.error("Loan %s timed out: %s", loan_id, result["message"])
        return result
    except WebDriverException as exc:
        result["message"] = f"Browser error: {exc}"
        log.error("Loan %s browser error: %s", loan_id, exc)
        return result
    except Exception as exc:
        result["message"] = str(exc)
        log.exception("Loan %s failed: %s", loan_id, exc)
        return result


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
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(results)


def summarize_results(results: list[dict[str, str]]) -> dict[str, int | float]:
    counts = {key: 0 for key in STATUS_LABELS if key != "pending"}
    total_amount = 0.0
    applied_amount = 0.0
    for row in results:
        status = row.get("status", "error")
        if status not in counts:
            status = "error"
        counts[status] = counts.get(status, 0) + 1
        try:
            amount = parse_amount(str(row.get("amount", "0")))
        except ValueError:
            amount = 0.0
        total_amount += amount
        if status == "success":
            applied_amount += amount
    return {
        "total": len(results),
        **counts,
        "total_amount": total_amount,
        "applied_amount": applied_amount,
        "captured_amount": applied_amount,
    }
