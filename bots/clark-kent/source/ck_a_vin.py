"""CK-A-13 — VIN scrape from vehicle popup (read-only)."""
from __future__ import annotations

import time
from typing import Any, Callable

from ck_a_product import is_auto_plan, normalize_vin, status_is_pending_vin, vin_is_on_file

VEHICLE_LINK_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_lnkVehicle"
VIN_INPUT_ID = "txtVin"
VIN_FINDING_MISSING = "Missing VIN number"
VIN_FINDING_NEEDS_VERIFIED = "VIN Needs to Be Verified"
VIN_SCRAPE_BUDGET_SECONDS = 12.0
VIN_POLL_INTERVAL_SECONDS = 0.25

READ_VIN_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const el = document.getElementById(arguments[0]);
if (!el) return '';
return norm(el.value || el.getAttribute('value') || '');
"""

READ_ANY_VIN_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const direct = document.getElementById('txtVin');
if (direct) {
  const v = norm(direct.value || direct.getAttribute('value') || '');
  if (v) return v;
}
const nodes = document.querySelectorAll('input[id*="Vin" i], input[id*="VIN" i], input[name*="Vin" i]');
for (const el of nodes) {
  const v = norm(el.value || el.getAttribute('value') || '');
  if (v.length >= 11) return v;
}
return '';
"""

READ_VEHICLE_LINK_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const el = document.getElementById(arguments[0]);
if (!el) return { present: false, text: '', onclick: '' };
const text = norm(el.innerText || el.textContent);
const onclick = norm(el.getAttribute('onclick') || '');
return {
  present: !!(text || onclick || el.href),
  text: text,
  onclick: onclick,
};
"""

OPEN_VEHICLE_JS = """
const el = document.getElementById(arguments[0]);
if (!el) return false;
const onclick = (el.getAttribute('onclick') || '').trim();
if (onclick && onclick.includes('OpenVehicleWindow')) {
  try { eval(onclick); return true; } catch (e) {}
}
try { el.click(); return true; } catch (e2) {}
try { el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true })); return true; } catch (e3) {}
return false;
"""


def vehicle_link_present(driver) -> bool:
    data = driver.execute_script(READ_VEHICLE_LINK_JS, VEHICLE_LINK_ID) or {}
    if not data.get("present"):
        return False
    text = str(data.get("text") or "").strip()
    onclick = str(data.get("onclick") or "").strip()
    return bool(text or "OpenVehicleWindow" in onclick)


def _read_vin_from_current_context(driver) -> str:
    raw = driver.execute_script(READ_ANY_VIN_JS) or ""
    if raw:
        return normalize_vin(raw)
    return normalize_vin(driver.execute_script(READ_VIN_JS, VIN_INPUT_ID) or "")


def _find_vin_in_frames(driver, depth: int = 0, max_depth: int = 2) -> str:
    from selenium.webdriver.common.by import By

    vin = _read_vin_from_current_context(driver)
    if vin:
        return vin
    if depth >= max_depth:
        return ""
    for frame in driver.find_elements(By.TAG_NAME, "iframe"):
        try:
            driver.switch_to.frame(frame)
            vin = _find_vin_in_frames(driver, depth + 1, max_depth)
            driver.switch_to.parent_frame()
            if vin:
                return vin
        except Exception:
            try:
                driver.switch_to.parent_frame()
            except Exception:
                pass
    return ""


def _close_extra_windows(driver, main_handle: str) -> None:
    for handle in list(driver.window_handles):
        if handle != main_handle:
            try:
                driver.switch_to.window(handle)
                driver.close()
            except Exception:
                pass
    try:
        driver.switch_to.window(main_handle)
    except Exception:
        pass


def _close_vehicle_popup(driver) -> None:
    try:
        from selenium.webdriver.common.by import By

        driver.switch_to.default_content()
        for selector in (".rwCloseButton", "a.rwCloseButton"):
            for btn in driver.find_elements(By.CSS_SELECTOR, selector):
                if btn.is_displayed():
                    driver.execute_script("arguments[0].click();", btn)
                    time.sleep(0.15)
                    return
    except Exception:
        pass


def _poll_for_vin(driver, main_handle: str, deadline: float) -> str:
    """Poll default content, new windows, and shallow iframes until deadline."""
    while time.monotonic() < deadline:
        try:
            driver.switch_to.window(main_handle)
        except Exception:
            pass
        driver.switch_to.default_content()
        vin = _find_vin_in_frames(driver)
        if vin:
            return vin

        for handle in driver.window_handles:
            if handle == main_handle:
                continue
            try:
                driver.switch_to.window(handle)
                vin = _find_vin_in_frames(driver)
                if vin:
                    return vin
            except Exception:
                continue

        time.sleep(VIN_POLL_INTERVAL_SECONDS)
    return ""


def read_vin_from_vehicle_popup(
    driver,
    wait,
    log_fn: Callable[[str], None],
) -> tuple[str, str]:
    """Return (vin, status) where status is ok, empty, skipped, or unknown."""
    from payment_core import _ensure_main_window, open_policy_tab

    _ = wait  # VIN uses its own short budget — do not inherit 45s analysis waits.
    open_policy_tab(driver, "Details")
    driver.switch_to.default_content()

    if not vehicle_link_present(driver):
        return "", "skipped"

    main_handle = driver.current_window_handle
    deadline = time.monotonic() + VIN_SCRAPE_BUDGET_SECONDS
    started = time.monotonic()

    try:
        opened = bool(driver.execute_script(OPEN_VEHICLE_JS, VEHICLE_LINK_ID))
        if not opened:
            log_fn("CK-A-13 vehicle link click failed")
            return "", "unknown"

        vin = _poll_for_vin(driver, main_handle, deadline)
        _close_extra_windows(driver, main_handle)
        _close_vehicle_popup(driver)
        _ensure_main_window(driver)
        open_policy_tab(driver, "Details")

        elapsed = round(time.monotonic() - started, 1)
        log_fn(f"CK-A-13 VIN scrape vin={vin!r} ({elapsed}s)")
        return vin, "ok" if vin else "empty"
    except Exception as exc:
        log_fn(f"CK-A-13 VIN scrape failed ({type(exc).__name__}: {exc})")
        try:
            _close_extra_windows(driver, main_handle)
            _ensure_main_window(driver)
            open_policy_tab(driver, "Details")
        except Exception:
            pass
        return "", "unknown"


def requires_vin_on_file(product: str, coverage: str = "") -> bool:
    """Auto VSC plans require a VIN — Home, Addon1, CE, Autoplan 5 do not."""
    return is_auto_plan(product, coverage)


def classify_vin_finding(
    vin_raw: str,
    product: str = "",
    coverage: str = "",
    *,
    contract_status: str = "",
) -> str:
    """Missing VIN if vehicle VIN field is blank; Needs Verified if VIN present + Pending VIN status."""
    pending = status_is_pending_vin(contract_status)
    if vin_is_on_file(vin_raw):
        if pending:
            return VIN_FINDING_NEEDS_VERIFIED
        return ""
    if pending or requires_vin_on_file(product, coverage):
        return VIN_FINDING_MISSING
    return ""


def evaluate_vin_check(
    vin_live: str,
    product: str,
    coverage: str,
    *,
    has_vehicle_link: bool,
    scrape_status: str = "ok",
    contract_status: str = "",
) -> dict[str, str]:
    base = {
        "VIN_Live": "",
        "VIN_Result": "OK",
        "VIN_Finding": "",
        "VIN_Check": "",
        "VIN_Vehicle_Link": "True" if has_vehicle_link else "False",
    }
    pending = status_is_pending_vin(contract_status)
    if not has_vehicle_link:
        if pending:
            base["VIN_Result"] = "Incorrect"
            base["VIN_Finding"] = VIN_FINDING_MISSING
            base["VIN_Check"] = VIN_FINDING_MISSING
        return base
    if scrape_status == "unknown" and not pending:
        base["VIN_Result"] = "Unknown"
        return base
    vin_present = vin_is_on_file(vin_live)
    if vin_present:
        base["VIN_Live"] = normalize_vin(vin_live)
        if pending:
            base["VIN_Result"] = "Incorrect"
            base["VIN_Finding"] = VIN_FINDING_NEEDS_VERIFIED
            base["VIN_Check"] = VIN_FINDING_NEEDS_VERIFIED
            return base
        if not requires_vin_on_file(product, coverage):
            return base
        base["VIN_Result"] = "OK"
        return base
    if pending or requires_vin_on_file(product, coverage):
        if scrape_status == "unknown" and not pending:
            base["VIN_Result"] = "Unknown"
            return base
        base["VIN_Result"] = "Incorrect"
        base["VIN_Finding"] = VIN_FINDING_MISSING
        base["VIN_Check"] = VIN_FINDING_MISSING
    return base


def run_ck_a_vin_check(
    driver,
    wait,
    *,
    product_live: str = "",
    coverage_live: str = "",
    contract_status: str = "",
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    _log = log_fn or (lambda _msg: None)
    has_link = vehicle_link_present(driver)
    if not has_link:
        _log("CK-A-13 no vehicle link — skip VIN scrape")
        return evaluate_vin_check(
            "",
            product_live,
            coverage_live,
            has_vehicle_link=False,
            contract_status=contract_status,
        )
    vin, status = read_vin_from_vehicle_popup(driver, wait, _log)
    return evaluate_vin_check(
        vin,
        product_live,
        coverage_live,
        has_vehicle_link=True,
        scrape_status=status,
        contract_status=contract_status,
    )
