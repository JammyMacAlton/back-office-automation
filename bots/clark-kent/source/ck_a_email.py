"""CK-A-07 contact email validation via PrivateCompany1 Validate Email action."""
from __future__ import annotations

import time
from typing import Any

from urllib.parse import urljoin

from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

EMAIL_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rcbEmail_Input"
EMAIL_DROPDOWN_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rcbEmail_DropDown"
CONTACT_LINK_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_lnkContact"
ERROR_LABEL_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_lblErrorMessage"
POLICY_READY_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtUser"

EMAIL_FINDING_INVALID = "Invalid email — mailbox does not exist"
EMAIL_FINDING_MISSING = "Email missing on contact"


def is_email_validation_exempt(email: str) -> bool:
    """Internal / phone-as-email addresses — skip PrivateCompany1 Validate; treat as passing."""
    text = (email or "").strip().lower()
    if not text or "@" not in text:
        return False
    _local, _, domain = text.partition("@")
    if not domain:
        return False
    if domain == "example.com":
        return True
    if domain == "example.net":
        return True
    return False


def read_email_state(driver) -> dict[str, Any]:
    return driver.execute_script(
        """
        function norm(s) {
          return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
        }
        const inp = document.getElementById(arguments[0]);
        const err = document.getElementById(arguments[1]);
        return {
          email: inp ? norm(inp.value || inp.getAttribute('value')) : '',
          email_title: inp ? norm(inp.getAttribute('title')) : '',
          error_text: err ? norm(err.innerText || err.textContent) : '',
          error_visible: err ? !!(err.offsetParent || err.getClientRects().length) : false,
        };
        """,
        EMAIL_INPUT_ID,
        ERROR_LABEL_ID,
    ) or {}


def click_validate_email(driver, wait: WebDriverWait) -> None:
    _dismiss_overlays(driver)
    email = wait.until(EC.presence_of_element_located((By.ID, EMAIL_INPUT_ID)))
    driver.execute_script(
        "arguments[0].scrollIntoView({block:'center', inline:'nearest'});",
        email,
    )
    ActionChains(driver).move_to_element(email).double_click(email).perform()

    dropdown = WebDriverWait(driver, 10).until(
        EC.visibility_of_element_located((By.ID, EMAIL_DROPDOWN_ID))
    )
    validate_li = dropdown.find_element(
        By.XPATH,
        ".//li[contains(@class,'rcbItem') or contains(@class,'rcbHovered')]"
        "[normalize-space(.)='Validate Email']",
    )
    ActionChains(driver).move_to_element(validate_li).pause(0.12).click(validate_li).perform()


def wait_validate_result(driver, timeout: float = 15.0) -> tuple[dict[str, Any], int]:
    t0 = time.perf_counter()

    def _done(d) -> dict[str, Any] | bool:
        state = read_email_state(d)
        if (state.get("error_text") or "").strip():
            return state
        if "validated" in (state.get("email_title") or "").lower():
            return state
        return False

    state = WebDriverWait(driver, timeout).until(_done)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return state, elapsed_ms


def evaluate_email_exempt(state: dict[str, Any]) -> dict[str, str]:
    email = (state.get("email") or "").strip()
    return {
        "Email_Live": email,
        "Email_ValidateAction": "skipped",
        "Email_PrivateCompany1Message": "Internal email — validation skipped",
        "Email_Result": "OK",
        "Email_Finding": "",
    }


def evaluate_email_state(state: dict[str, Any]) -> dict[str, str]:
    email = (state.get("email") or "").strip()
    err = (state.get("error_text") or "").strip()
    title = (state.get("email_title") or "").strip()

    if is_email_validation_exempt(email):
        return evaluate_email_exempt(state)

    if not email:
        return {
            "Email_Live": "",
            "Email_ValidateAction": "skipped",
            "Email_PrivateCompany1Message": "",
            "Email_Result": "N/A",
            "Email_Finding": EMAIL_FINDING_MISSING,
        }
    if err:
        return {
            "Email_Live": email,
            "Email_ValidateAction": "Validate Email",
            "Email_PrivateCompany1Message": err,
            "Email_Result": "Incorrect",
            "Email_Finding": EMAIL_FINDING_INVALID,
        }
    if "validated" in title.lower():
        return {
            "Email_Live": email,
            "Email_ValidateAction": "Validate Email",
            "Email_PrivateCompany1Message": title,
            "Email_Result": "OK",
            "Email_Finding": "",
        }
    return {
        "Email_Live": email,
        "Email_ValidateAction": "Validate Email",
        "Email_PrivateCompany1Message": err or title,
        "Email_Result": "Unknown",
        "Email_Finding": "",
    }


PHONE1_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtPhone1"


def resolve_contact_url(driver, href: str) -> str:
    raw = str(href or "").strip()
    if not raw or raw.lower().startswith("javascript:"):
        return ""
    return urljoin(str(getattr(driver, "current_url", "") or ""), raw)


def read_contact_link(driver) -> dict[str, str]:
    data = driver.execute_script(
        """
        function norm(s) {
          return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
        }
        const el = document.getElementById(arguments[0]);
        if (!el) return {href: '', name: ''};
        return {
          href: el.href || el.getAttribute('href') || '',
          name: norm(el.innerText || el.textContent),
        };
        """,
        CONTACT_LINK_ID,
    ) or {}
    return {
        "href": str(data.get("href") or "").strip(),
        "name": str(data.get("name") or "").strip(),
    }


def _on_contact_form(driver) -> bool:
    try:
        return bool(
            driver.execute_script(
                "return !!(document.getElementById(arguments[0]) "
                "|| document.getElementById(arguments[1]));",
                EMAIL_INPUT_ID,
                PHONE1_INPUT_ID,
            )
        )
    except Exception:
        return False


def _dismiss_overlays(driver) -> None:
    try:
        from payment_core import dismiss_alerts

        dismiss_alerts(driver, timeout=0.4)
    except Exception:
        pass
    driver.execute_script(
        """
        document.querySelectorAll(
          '.rwCloseButton, a.rwCloseButton, .ui.modal.visible .close, [aria-label="Close"]'
        ).forEach(function(el) { try { el.click(); } catch (e) {} });
        """
    )


def _wait_contact_form(driver, wait: WebDriverWait, detail: str) -> None:
    try:
        wait.until(_on_contact_form)
    except TimeoutException as exc:
        raise TimeoutException(
            f"{detail} url={getattr(driver, 'current_url', '')!r}"
        ) from exc


def _open_contact_url(driver, wait: WebDriverWait, href: str) -> None:
    from payment_core import _ensure_main_window, _wait_ajax_settle

    target = resolve_contact_url(driver, href)
    if not target:
        raise TimeoutException("Contact href was empty")
    _ensure_main_window(driver)
    driver.switch_to.default_content()
    driver.get(target)
    _wait_ajax_settle(driver, seconds=1.0)
    _wait_contact_form(driver, wait, f"Contact form missing after GET {target!r}")


def open_contact_from_policy(
    driver,
    wait: WebDriverWait,
    *,
    contact_href: str = "",
    contact_name: str = "",
) -> str:
    # Click the customer name on policy, then GET contact.aspx if needed.
    # Do not wait on txtUser / the Details tab.
    driver.switch_to.default_content()
    _dismiss_overlays(driver)
    link = read_contact_link(driver)
    name = contact_name or link.get("name") or ""
    href = contact_href or link.get("href") or ""

    elements = driver.find_elements(By.ID, CONTACT_LINK_ID)
    if elements:
        contact = elements[0]
        name = name or (contact.text or "").strip()
        live_href = contact.get_attribute("href") or href
        driver.execute_script(
            "arguments[0].scrollIntoView({block:'center', inline:'nearest'});",
            contact,
        )
        _click_contact_element(driver, contact)
        try:
            WebDriverWait(driver, 8).until(_on_contact_form)
            return name
        except TimeoutException:
            if resolve_contact_url(driver, live_href):
                _open_contact_url(driver, wait, live_href)
                return name
            raise TimeoutException(
                f"Contact click did not open form url={getattr(driver, 'current_url', '')!r}"
            ) from None

    if resolve_contact_url(driver, href):
        _open_contact_url(driver, wait, href)
        return name
    raise TimeoutException("Contact name link was not on the page")


def _click_contact_element(driver, contact) -> None:
    href = (contact.get_attribute("href") or "").strip()
    try:
        contact.click()
    except Exception:
        try:
            driver.execute_script("arguments[0].click();", contact)
        except Exception:
            pass
    if _on_contact_form(driver):
        return
    try:
        driver.execute_script(
            "var el = document.getElementById(arguments[0]); if (el) el.click();",
            CONTACT_LINK_ID,
        )
    except Exception:
        pass
    if _on_contact_form(driver):
        return
    if href.lower().startswith("javascript:"):
        snippet = href.split(":", 1)[1].strip()
        if snippet:
            driver.execute_script(snippet)


def run_ck_a_email_validation(driver, wait: WebDriverWait | None = None) -> dict[str, str]:
    return run_ck_a_contact_checks(driver, wait)


def run_ck_a_contact_checks(
    driver,
    wait: WebDriverWait | None = None,
    *,
    recording_cache: dict | None = None,
    product_live: str = "",
    coverage_live: str = "",
    contact_href: str = "",
    contact_name: str = "",
) -> dict[str, str]:
    """Open contact once — email validation + Telephone/Alternate recording match (CK-A-07 / CK-A-11)."""
    from ck_a_recording import evaluate_recording_match, read_phones_from_details

    wait = wait or WebDriverWait(driver, 45)
    contact_name = open_contact_from_policy(
        driver,
        wait,
        contact_href=contact_href,
        contact_name=contact_name,
    )
    phones = read_phones_from_details(driver)
    recording_out = evaluate_recording_match(
        phones.get("Phone1_Live") or "",
        recording_cache,
        phone2_live=phones.get("Phone2_Live") or "",
        product=product_live,
        coverage=coverage_live,
    )
    recording_out["Telephone_Live"] = phones.get("Phone1_Live") or ""
    recording_out["AlternatePhone_Live"] = phones.get("Phone2_Live") or ""

    before = read_email_state(driver)
    email_live = (before.get("email") or "").strip()
    if not email_live:
        out = evaluate_email_state(before)
        out["Contact_Name"] = contact_name
        out.update(recording_out)
        return out
    if is_email_validation_exempt(email_live):
        out = evaluate_email_exempt(before)
        out["Contact_Name"] = contact_name
        out.update(recording_out)
        return out

    email_wait = WebDriverWait(driver, 12)
    state = before
    try:
        click_validate_email(driver, email_wait)
        try:
            state, _elapsed_ms = wait_validate_result(driver, timeout=15.0)
        except TimeoutException:
            state = read_email_state(driver)
    except TimeoutException:
        state = read_email_state(driver)

    out = evaluate_email_state(state)
    out["Contact_Name"] = contact_name
    out.update(recording_out)
    return out
