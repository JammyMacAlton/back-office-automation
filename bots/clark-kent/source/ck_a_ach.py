"""CK-A-12 — read-only ACH Checking validation (Financing → Add/Edit Methods)."""
from __future__ import annotations

import logging
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

_BOTS_SHARED = Path(__file__).resolve().parents[2] / "_shared"
if str(_BOTS_SHARED) not in sys.path:
    sys.path.insert(0, str(_BOTS_SHARED))
from privatecompany1_option_text import option_text as _option_text  # noqa: E402
from privatecompany1_option_text import selected_option_text_js as _selected_option_text_js  # noqa: E402
import privatecompany1_method_load as _iml  # noqa: E402  (2026-12-04: click a saved method until it has really loaded)

from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

logger = logging.getLogger(__name__)

FINANCE_PAYMENT_METHOD_ID = (
    "ctl00_ContentPlaceHolder1_DetailsFormView_ddlFinancePaymentMethod"
)
ADD_EDIT_DIALOG_WRAPPER = (
    "RadWindowWrapper_ctl00_ContentPlaceHolder1_AddEditPaymentMethodDialog"
)
ADD_EDIT_IFRAME_NAME = "AddEditPaymentMethodDialog"

FINDING_ACH_SAVINGS = "ACH Savings on file"
FINDING_INCOMPLETE_PREFIX = "Incomplete ACH Checking"
FINDING_CC_GOOD = "CC - Good"
FINDING_ACH_GOOD = "ACH - Good"
FINDING_NO_CC = "No payment method"
FINDING_ACH_OVERRode = "ACH overrode CC"

ACH_TRANSIT_DIGITS = 9
ACH_ACCOUNT_DIGIT_MIN = 5

READ_PAYMENT_SOURCE_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const ddl = document.getElementById(arguments[0]);
if (!ddl) return '';
const opt = ddl.options[ddl.selectedIndex];
return norm(opt ? (opt.text || opt.innerText || opt.textContent) : '');
"""


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def digits_only(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def is_ach_savings(source_type: str) -> bool:
    return "savings" in normalize_text(source_type).lower()


def is_ach_checking(source_type: str) -> bool:
    low = normalize_text(source_type).lower()
    return "ach" in low and "checking" in low


def is_masked_account(value: str) -> bool:
    raw = normalize_text(value)
    if not raw:
        return False
    if re.search(r"[.\u00B7\u2022*]{2,}", raw):
        return True
    if len(digits_only(raw)) <= 4:
        return True
    return False


def is_full_ach_account(value: str) -> bool:
    return (not is_masked_account(value)) and len(digits_only(value)) >= ACH_ACCOUNT_DIGIT_MIN


def validate_transit(raw: str) -> str:
    digits = digits_only(raw)
    if not digits:
        return "missing Transit #"
    if len(digits) != ACH_TRANSIT_DIGITS:
        return f"invalid Transit # ({len(digits)} digits, need {ACH_TRANSIT_DIGITS})"
    return ""


def validate_account(raw: str) -> str:
    if not normalize_text(raw):
        return "missing Account #"
    if is_masked_account(raw):
        return "missing Account # (masked or last-4 only)"
    if not is_full_ach_account(raw):
        return "missing Account #"
    return ""


def validate_bank(raw: str) -> str:
    if not normalize_text(raw):
        return "missing Bank Name"
    return ""


def evaluate_ach_method(source_type: str, transit: str, account: str, bank: str) -> list[str]:
    """Return issue fragments for one ACH method (empty = OK for that method)."""
    st = normalize_text(source_type)
    if not st or "ach" not in st.lower():
        return []
    if is_ach_savings(st):
        return [FINDING_ACH_SAVINGS]
    if not is_ach_checking(st):
        return []
    issues: list[str] = []
    for check in (validate_transit(transit), validate_account(account), validate_bank(bank)):
        if check and check not in issues:
            issues.append(check)
    return issues


def classify_payment_source_kind(payment_source: str) -> str:
    """Classify Financing Payment Source text (cc, ach, monthly_invoice, other, skip, none)."""
    text = normalize_text(payment_source)
    low = text.lower()
    if not text or low == "-1" or "add/edit" in low:
        return "skip"
    if low == "monthly invoice" or "monthly invoice" in low:
        return "monthly_invoice"
    if any(
        token in low
        for token in (
            "ach checking",
            "ach savings",
            "ach",
            "checking",
            "savings",
            "bank account",
        )
    ):
        return "ach"
    brands = (
        "visa",
        "master",
        "mastercard",
        "amex",
        "american express",
        "discover",
        "debit",
        "credit card",
    )
    if any(b in low for b in brands):
        return "cc"
    if re.search(r"[*•]{2,}", text):
        return "cc"
    return "other"


def _method_dedupe_key(data: dict[str, str]) -> str:
    if data.get("Method Kind") == "Card":
        return (
            f"card|{normalize_text(data.get('Source Type', ''))}|"
            f"{digits_only(data.get('Account #', ''))}"
        )
    return (
        f"ach|{digits_only(data.get('Transit #', ''))}|"
        f"{digits_only(data.get('Account #', ''))}"
    )


def evaluate_payment_methods(
    methods: list[dict[str, str]],
    *,
    payment_source: str = "",
    payment_source_kind: str = "",
) -> dict[str, str]:
    """Pure CC + ACH verdict from scraped payment methods and Payment Source."""
    cards = [m for m in methods if m.get("Method Kind") == "Card"]
    ach_verdict = evaluate_ach_methods(methods)

    out: dict[str, str] = {
        **ach_verdict,
        "CC_Result": "N/A",
        "CC_Finding": "",
        "CC_Check": "",
    }

    has_ach = any(
        normalize_text(m.get("Source Type", "")).lower().find("ach") >= 0 for m in methods
    )

    if cards:
        out["CC_Result"] = "OK"
        out["CC_Check"] = FINDING_CC_GOOD
    elif has_ach:
        out["CC_Result"] = "Incorrect"
        out["CC_Finding"] = FINDING_ACH_OVERRode
        out["CC_Check"] = FINDING_ACH_OVERRode
    else:
        out["CC_Result"] = "Incorrect"
        out["CC_Finding"] = FINDING_NO_CC
        out["CC_Check"] = FINDING_NO_CC

    if ach_verdict.get("ACH_Result") == "OK" and any(
        normalize_text(m.get("Source Type", "")).lower().find("ach") >= 0 for m in methods
    ):
        out["ACH_Check"] = FINDING_ACH_GOOD

    return out


def evaluate_ach_methods(methods: list[dict[str, str]]) -> dict[str, str]:
    """Pure verdict from scraped ACH method dicts."""
    ach_methods = [
        m
        for m in methods
        if normalize_text(m.get("Source Type", "")).lower().find("ach") >= 0
    ]
    if not ach_methods:
        return {
            "ACH_Result": "N/A",
            "ACH_Finding": "",
            "ACH_Check": "",
        }

    all_issues: list[str] = []
    savings_hit = False
    primary = ach_methods[0]
    for method in ach_methods:
        issues = evaluate_ach_method(
            method.get("Source Type", ""),
            method.get("Transit #", ""),
            method.get("Account #", ""),
            method.get("Bank", ""),
        )
        if FINDING_ACH_SAVINGS in issues:
            savings_hit = True
        for issue in issues:
            if issue == FINDING_ACH_SAVINGS:
                if FINDING_ACH_SAVINGS not in all_issues:
                    all_issues.append(FINDING_ACH_SAVINGS)
            elif issue not in all_issues:
                all_issues.append(issue)

    if savings_hit and not any(i.startswith("missing") or i.startswith("invalid") for i in all_issues if i != FINDING_ACH_SAVINGS):
        finding = FINDING_ACH_SAVINGS
        check = FINDING_ACH_SAVINGS
        result = "Incorrect"
    elif all_issues:
        parts = [i for i in all_issues if i != FINDING_ACH_SAVINGS]
        if FINDING_ACH_SAVINGS in all_issues:
            parts.insert(0, FINDING_ACH_SAVINGS)
        detail = "; ".join(parts) if parts else FINDING_ACH_SAVINGS
        finding = f"{FINDING_INCOMPLETE_PREFIX} — {detail}" if parts else FINDING_ACH_SAVINGS
        check = finding
        result = "Incorrect"
    else:
        finding = ""
        check = ""
        result = "OK"

    return {
        "ACH_Result": result,
        "ACH_Finding": finding,
        "ACH_Check": check,
    }


def _read_field_value(driver, element_id: str) -> str:
    elements = driver.find_elements(By.ID, element_id)
    if not elements:
        return ""
    return normalize_text(elements[0].get_attribute("value"))


def _click_reveal_ach(driver, wait: WebDriverWait) -> None:
    buttons = driver.find_elements(By.ID, "ibtnViewACHAccount")
    if not buttons:
        return
    driver.execute_script("arguments[0].click();", buttons[0])
    time.sleep(0.4)

    def _full(_d=None) -> bool:
        return is_full_ach_account(_read_field_value(driver, "txtACHAccountNum"))

    try:
        wait.until(_full)
    except TimeoutException:
        pass


def _extract_current_method(driver, wait: WebDriverWait) -> dict[str, str] | None:
    try:
        wait.until(EC.presence_of_element_located((By.ID, "ddlSourceType")))
    except TimeoutException:
        return None
    source_el = driver.find_element(By.ID, "ddlSourceType")
    source_type = normalize_text(
        _selected_option_text_js(driver, source_el)
        or _option_text(Select(source_el).first_selected_option)
    )
    owner = _read_field_value(driver, "txtOwnerName")
    if "ach" not in source_type.lower():
        return {
            "Source Type": source_type,
            "Owner Name": owner,
            "Method Kind": "Card",
            "Transit #": "",
            "Account #": _read_field_value(driver, "txtCreditCardNum"),
            "Bank": "",
        }
    _click_reveal_ach(driver, wait)
    transit = _read_field_value(driver, "txtACHTransitNum")
    account = _read_field_value(driver, "txtACHAccountNum")
    bank = _read_field_value(driver, "rcbBank_Input")
    return {
        "Source Type": source_type,
        "Owner Name": owner,
        "Method Kind": "ACH",
        "Transit #": transit,
        "Account #": account,
        "Bank": bank,
    }


def _open_add_edit_popup(driver, wait: WebDriverWait, log_fn: Callable[[str], None]) -> bool:
    driver.switch_to.default_content()
    try:
        method_el = wait.until(
            EC.presence_of_element_located((By.ID, FINANCE_PAYMENT_METHOD_ID))
        )
    except TimeoutException:
        log_fn("CK-A-12 Add/Edit Methods select not found")
        return False
    disabled = driver.execute_script(
        "return arguments[0].getAttribute('disabled');", method_el
    ) or ""
    if disabled:
        driver.execute_script("arguments[0].removeAttribute('disabled');", method_el)
        driver.execute_script("arguments[0].classList.remove('aspNetDisabled');", method_el)
        time.sleep(0.3)
    Select(method_el).select_by_value("-1")
    log_fn("CK-A-12 selected Add/Edit Methods")
    time.sleep(0.5)
    wait.until(EC.visibility_of_element_located((By.ID, ADD_EDIT_DIALOG_WRAPPER)))
    wait.until(EC.presence_of_element_located((By.NAME, ADD_EDIT_IFRAME_NAME)))
    return True


def _close_add_edit_popup(driver, wait: WebDriverWait) -> None:
    try:
        driver.switch_to.default_content()
        close_btn = wait.until(
            EC.element_to_be_clickable(
                (By.CSS_SELECTOR, f"#{ADD_EDIT_DIALOG_WRAPPER} .rwCloseButton")
            )
        )
        driver.execute_script("arguments[0].click();", close_btn)
        time.sleep(0.3)
    except Exception:
        pass


def _collect_methods_in_popup(
    driver, wait: WebDriverWait, log_fn: Callable[[str], None], unloaded: list[str] | None = None
) -> list[dict[str, str]]:
    iframe = driver.find_element(By.NAME, ADD_EDIT_IFRAME_NAME)
    driver.switch_to.frame(iframe)
    collected: list[dict[str, str]] = []
    seen: set[str] = set()

    list_items = driver.find_elements(By.CSS_SELECTOR, "ul.rlbList li.rlbItem")
    if list_items:
        count = len(list_items)
        log_fn(f"CK-A-12 walking {count} payment method list item(s)")
        for idx in range(count):
            items = driver.find_elements(By.CSS_SELECTOR, "ul.rlbList li.rlbItem")
            if idx >= len(items):
                break
            try:
                click_target = items[idx].find_element(By.CSS_SELECTOR, ".rlbText")
            except Exception:
                click_target = items[idx]
            # 2026-12-04 (Owner): PrivateCompany1's new screen - wait for "Editing <method>", re-click if it did not load
            # (12/04 08:32 run: ACH 0 of 194 + stale-element cells). A method that never loads is reported, not guessed.
            item_text = _iml.item_label(items[idx])
            if not _iml.click_until_loaded(
                driver, click_target, item_text,
                refind=lambda t=item_text: _iml.find_item_by_label(driver, t), log=log_fn,
            ):
                if unloaded is not None:
                    unloaded.append(item_text or f"method {idx + 1}")
                continue
            data = _extract_current_method(driver, wait)
            if not data:
                continue
            key = _method_dedupe_key(data)
            if key in seen:
                continue
            seen.add(key)
            collected.append(data)
        return collected

    method_select = None
    for candidate in (
        "ddlPaymentMethod",
        "ddlPaymentMethods",
        "ddlMethod",
        "ddlPayMethod",
    ):
        matches = driver.find_elements(By.ID, candidate)
        if matches:
            method_select = matches[0]
            break
    if method_select is None:
        data = _extract_current_method(driver, wait)
        return [data] if data else []

    select = Select(method_select)
    for opt in select.options:
        label = normalize_text(_option_text(opt))
        value = normalize_text(opt.get_attribute("value"))
        if not value or label == "--Add/Edit Methods--" or value == "-1":
            continue
        select.select_by_value(value)
        time.sleep(0.35)
        data = _extract_current_method(driver, wait)
        if not data:
            continue
        key = _method_dedupe_key(data)
        if key in seen:
            continue
        seen.add(key)
        collected.append(data)
    return collected


def run_ck_a_ach_check(
    driver,
    *,
    log_fn: Callable[[str], None] | None = None,
    wait_seconds: int = 30,
) -> dict[str, str]:
    """CK-A-12: scrape payment methods; validate CC on file + ACH Checking."""
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    wait = WebDriverWait(driver, wait_seconds)
    base = evaluate_payment_methods([])

    try:
        from payment_core import _selected_payment_method_kind, open_policy_tab

        open_policy_tab(driver, "Financing")
        payment_source = normalize_text(
            driver.execute_script(READ_PAYMENT_SOURCE_JS, FINANCE_PAYMENT_METHOD_ID) or ""
        )
        source_kind = _selected_payment_method_kind(driver).get("kind", "")
        _log(f"CK-A-12 payment source on Financing={payment_source!r} kind={source_kind!r}")

        if not _open_add_edit_popup(driver, wait, _log):
            base["ACH_Result"] = "Unknown"
            base["ACH_Finding"] = "Add/Edit Payment Methods unavailable"
            base["ACH_Check"] = base["ACH_Finding"]
            base["CC_Result"] = "Unknown"
            base["CC_Finding"] = base["ACH_Finding"]
            base["CC_Check"] = base["ACH_Finding"]
            return base

        unloaded: list[str] = []
        methods = _collect_methods_in_popup(driver, wait, _log, unloaded)
        _close_add_edit_popup(driver, wait)
        driver.switch_to.default_content()

        for method in methods:
            method["Payment Source"] = payment_source

        verdict = evaluate_payment_methods(
            methods,
            payment_source=payment_source,
            payment_source_kind=source_kind,
        )
        verdict["Payment_Source_Live"] = payment_source
        if unloaded:
            # Never call a method missing because PrivateCompany1 did not load it: anything not already OK becomes Unknown/Recheck.
            note = "Recheck - payment method didn't load: " + ", ".join(unloaded)
            for side in ("ACH", "CC"):
                if verdict.get(f"{side}_Result") != "OK":
                    verdict[f"{side}_Result"] = "Unknown"
                    verdict[f"{side}_Finding"] = note
                    verdict[f"{side}_Check"] = note
        _log(
            f"CK-A-12 ach={verdict.get('ACH_Result')} cc={verdict.get('CC_Result')} "
            f"methods={len(methods)} ach_finding={verdict.get('ACH_Finding')!r} "
            f"cc_check={verdict.get('CC_Check')!r}"
        )
        return verdict
    except Exception as exc:  # noqa: BLE001
        _log(f"CK-A-12 unavailable ({type(exc).__name__}: {exc})")
        try:
            driver.switch_to.default_content()
        except Exception:
            pass
        base["ACH_Result"] = "Unknown"
        base["ACH_Finding"] = f"{type(exc).__name__}: {exc}".strip().rstrip(":")
        base["ACH_Check"] = base["ACH_Finding"]
        base["CC_Result"] = "Unknown"
        base["CC_Finding"] = base["ACH_Finding"]
        base["CC_Check"] = base["ACH_Finding"]
        return base
