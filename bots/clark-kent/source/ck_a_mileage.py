"""CK-A — odometer / mileage match (Details label vs vehicle odometer)."""
from __future__ import annotations

import re
from typing import Any

from ck_a_product import is_consumer_electronics_plan, is_home_plan, is_addon1, normalize_text

ODOMETER_LABEL_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_lblOdometer"
VEHICLE_ODOMETER_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtVehicleOdometer"

FINDING_MILEAGE_MISMATCH = "Mileage does not match"
FINDING_MILEAGE_TRAILING_ZEROES = "Mileage ends in zeroes"

# v1.8.240 (Owner 10/28: "we dont want false flags") - the odometer only means something on a
# vehicle plan. Home and Consumer Electronics plans can carry leftover odometer values from a
# vehicle quote (<QUOTE_ID> = 12,000 and <QUOTE_ID> = 1,000 on 10/27 sales), so the mileage check is
# skipped on them. The rule (product text decides; a VIN is not needed):
#   * The first non-blank of: Details Product, Details Coverage, then (only when both are blank)
#     the sales-log ProductName / CoverageName / PlanType says Home or Consumer Electronics
#     -> SKIPPED: every mileage field blank, no flag, never Incorrect / Unknown.
#   * Anything else -> checked exactly as before: PrivateCompany VSC (M2M / metal / Yearly), PrivateCompany2 VSC,
#     PrivateCompany Auto, Autoplan 5, and a product that could not be read or is not recognized -
#     so a real vehicle is never hidden just because its product text was missing.
# v1.8.241 (Owner 10/29: "why are they getting mileage, addon 1 should skip mileage flags") -
# Addon1 plans are skipped the same way as Home / Consumer Electronics (blank mileage fields,
# no 'Mileage ends in zeroes' / 'Mileage does not match'). Matched case-insensitively on
# 'addon1' or 'addon 1' in the product text, e.g. "PrivateCompany Addon1", "Everything
# Breaks Addon1 M2M", coverage "Addon1 + Towing" / "Addon1 +" (10/29 S.D.I.R: <QUOTE_IDS>,
# <QUOTE_ID> were flagged before this fix).
MILEAGE_SKIP_LOG_PREFIX = "CK-A mileage check skipped: non-vehicle product"

# Row keys, most trusted first. Live Details reads (CK-A verdict / COMPLETE columns) beat the
# sales-log export columns.
_MILEAGE_PRODUCT_KEYS: tuple[str, ...] = (
    "Product_Live",
    "Product Name",
    "Coverage_Live",
    "Coverage",
    "ProductName",
    "CoverageName",
    "PlanType",
    "Plan Type",
)
_MILEAGE_RECORD_PRODUCT_KEYS: tuple[str, ...] = ("ProductName", "CoverageName", "PlanType", "Plan Type")

MILEAGE_VERDICT_KEYS: tuple[str, ...] = (
    "Mileage_Label",
    "Mileage_Vehicle",
    "Mileage_Match",
    "Mileage_Result",
    "Mileage_Finding",
    "Mileage_Check",
    "Mileage_Check_Result",
    "Mileage_Check_Finding",
)


def _first_product_text(values) -> str:
    for value in values:
        text = normalize_text(value)
        if text:
            return text
    return ""


def is_addon1_product_text(text: str) -> bool:
    """True for Addon1 plan text ('Addon1' or 'Addon 1', any case). v1.8.241."""
    text = normalize_text(text)
    if not text:
        return False
    if is_addon1(text):
        return True
    return "addon 1" in " ".join(text.lower().split())


def is_non_vehicle_product_text(text: str) -> bool:
    """True for Home / Consumer Electronics / Addon1 plan text - mileage is not judged."""
    text = normalize_text(text)
    if not text:
        return False
    return is_home_plan(text) or is_consumer_electronics_plan(text) or is_addon1_product_text(text)


def mileage_non_vehicle_product(
    product_live: str = "",
    coverage_live: str = "",
    record: dict[str, Any] | None = None,
) -> str:
    """Product text that makes this a non-vehicle plan (skip mileage), or '' to run the check."""
    rec = record or {}
    text = _first_product_text(
        [product_live, coverage_live, *(rec.get(k) for k in _MILEAGE_RECORD_PRODUCT_KEYS)]
    )
    return text if is_non_vehicle_product_text(text) else ""


def mileage_non_vehicle_product_for_row(row: dict[str, Any] | None) -> str:
    """Same rule for a finished row (CK-A verdict keys or COMPLETE / Findings columns)."""
    row = row or {}
    text = _first_product_text(row.get(k) for k in _MILEAGE_PRODUCT_KEYS)
    return text if is_non_vehicle_product_text(text) else ""


def skipped_mileage_verdict() -> dict[str, str]:
    """Mileage verdict for a non-vehicle plan: all blank, so nothing downstream flags it."""
    return {key: "" for key in MILEAGE_VERDICT_KEYS}

READ_MILEAGE_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const label = document.getElementById(arguments[0]);
const vehicle = document.getElementById(arguments[1]);
return {
  label: label ? norm(label.innerText || label.textContent) : '',
  vehicle: vehicle ? norm(vehicle.value || vehicle.getAttribute('value') || '') : '',
};
"""


def mileage_digits(raw: str) -> str:
    """Strip to digits only — '12,345 Miles' and '12,345' → '12345'.

    A period followed by exactly 3 digits is a thousands separator, same as a comma
    ('12.345' → '12345', '1.250.000' → '1250000'). Any other period starts a decimal part, which is
    dropped ('45,100.0' → '45100', '12345.00' → '12345', '12,345.00' → '12345') so it cannot add
    fake trailing zeroes. Leading zeroes are dropped ('000' → '0', '0100' → '100').
    """
    text = re.sub(r"(?<=\d)\.(?=\d{3}(?!\d))", "", str(raw or ""))
    text = re.sub(r"(?<=\d)\.\d*", "", text)
    digits = re.sub(r"\D", "", text)
    if not digits:
        return ""
    return digits.lstrip("0") or "0"


def format_mileage_display(digits: str) -> str:
    if not digits:
        return ""
    try:
        return f"{int(digits):,}"
    except ValueError:
        return digits


def mileage_ends_with_three_or_more_zeroes(raw: str) -> bool:
    """True when the digit mileage ends in 000, 0000, and so on. 84,300 and 100 do not."""
    digits = mileage_digits(raw)
    return len(digits) >= 3 and digits.endswith("000")


# Old name kept so existing callers keep working. The rule is now three zeroes (10/22).
mileage_ends_with_two_or_more_zeroes = mileage_ends_with_three_or_more_zeroes


def mileage_fields_match_phrase(label_raw: str, vehicle_raw: str) -> str:
    """How the two odometer fields compare. Blank when either field has no digits."""
    label_digits = mileage_digits(label_raw)
    vehicle_digits = mileage_digits(vehicle_raw)
    if not label_digits or not vehicle_digits:
        return ""
    if label_digits == vehicle_digits:
        return "fields match"
    return "fields do not match"


def trailing_zero_mileage_finding(label_raw: str = "", vehicle_raw: str = "") -> str:
    """Flag mileages that end in three or more zeroes, and say whether the fields match.

    A mismatch by itself is not a flag. 84,300 is not a flag. 84,000 and 100,000 are.
    """
    flagged: list[str] = []
    seen: set[str] = set()
    for raw in (label_raw, vehicle_raw):
        digits = mileage_digits(raw)
        if not mileage_ends_with_three_or_more_zeroes(digits):
            continue
        display = format_mileage_display(digits)
        if display and display not in seen:
            seen.add(display)
            flagged.append(display)
    if not flagged:
        return ""
    text = f"{FINDING_MILEAGE_TRAILING_ZEROES}: {', '.join(flagged)}"
    phrase = mileage_fields_match_phrase(label_raw, vehicle_raw)
    if phrase:
        text = f"{text} — {phrase}"
    return text


def evaluate_mileage_match(label_raw: str, vehicle_raw: str) -> dict[str, str]:
    label_digits = mileage_digits(label_raw)
    vehicle_digits = mileage_digits(vehicle_raw)
    label_disp = format_mileage_display(label_digits) or str(label_raw or "").strip()
    vehicle_disp = format_mileage_display(vehicle_digits) or str(vehicle_raw or "").strip()

    zero_finding = trailing_zero_mileage_finding(label_raw, vehicle_raw)
    out = {
        "Mileage_Label": label_disp,
        "Mileage_Vehicle": vehicle_disp,
        "Mileage_Match": "",
        "Mileage_Result": "Unknown",
        "Mileage_Finding": "",
        "Mileage_Check": zero_finding,
        "Mileage_Check_Result": "Incorrect" if zero_finding else "",
        "Mileage_Check_Finding": zero_finding,
    }
    if label_digits or vehicle_digits:
        if not zero_finding:
            out["Mileage_Check_Result"] = "OK"
    if not label_digits or not vehicle_digits:
        return out

    matched = label_digits == vehicle_digits
    out["Mileage_Match"] = "True" if matched else "False"
    if matched:
        out["Mileage_Result"] = "OK"
        out["Mileage_Finding"] = ""
    else:
        out["Mileage_Result"] = "Incorrect"
        out["Mileage_Finding"] = FINDING_MILEAGE_MISMATCH
    return out


def read_mileage_fields(driver) -> dict[str, str]:
    data = driver.execute_script(
        READ_MILEAGE_JS,
        ODOMETER_LABEL_ID,
        VEHICLE_ODOMETER_INPUT_ID,
    ) or {}
    return evaluate_mileage_match(
        str(data.get("label") or ""),
        str(data.get("vehicle") or ""),
    )


def run_ck_a_mileage_check(
    driver,
    *,
    log_fn=None,
    product_live: str = "",
    coverage_live: str = "",
    record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    _log = log_fn or (lambda _msg: None)
    non_vehicle = mileage_non_vehicle_product(product_live, coverage_live, record)
    if non_vehicle:
        _log(f"{MILEAGE_SKIP_LOG_PREFIX} {non_vehicle!r}")
        return skipped_mileage_verdict()
    verdict = read_mileage_fields(driver)
    _log(
        f"CK-A mileage label={verdict.get('Mileage_Label')!r} "
        f"vehicle={verdict.get('Mileage_Vehicle')!r} "
        f"match={verdict.get('Mileage_Match')!r} "
        f"zeroes={verdict.get('Mileage_Check')!r}"
    )
    return verdict
