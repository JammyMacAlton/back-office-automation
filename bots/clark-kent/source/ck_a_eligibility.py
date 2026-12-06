"""CK-A - PrivateCompany2 VSC eligibility by starting mileage and vehicle age (v1.8.242).

Owner 10/29: "Coverage plans with hig mileage that are not eligible for PrivateCompany2 Vsc's is a correct
policy" / "critical coverag is up to 275k ... the autoplan 5 is up to 25 years ... use this
updated mileage to do a check and make sure it is indeed eligible for a privatecompany2 vsc or not".

Source: "auto plan eligibility and rates 3.1.2026.pdf" (page says "Auto Products as of March 1,
2025") and the privatecompany Agent Notebook. Autoplan 5 limits are Owner's 10/29 call
(275,000 miles / 25 model years, not the notebook's 250,000 / 24).

The rule
--------
* A vehicle can get SOME PrivateCompany2 VSC when its starting mileage is at or under the highest PrivateCompany2 plan
  limit for its class (225,000 Class 1-13; 200,000 UPGRADE / Class 14-17) AND it is no more than
  20 model years old.
* Not PrivateCompany2 eligible + sold on a coverage plan = CORRECT policy:
    - Autoplan 5 / Autoplan 5 Plus within 275,000 miles and 25 model years, or
    - PrivateCompany VSC M2M within its own M2M coverage mileage limit (and 20 model years).
  The 'VIN on file - M2M plan not allowed' Incorrect Product flag is cleared and the Product Check
  shows ELIGIBILITY_NOTE_MARKER instead.
* Autoplan 5 over 275,000 miles or over 25 model years -> Incorrect Product,
  FINDING_CRITICAL_INELIGIBLE.
* PrivateCompany2 eligible -> nothing changes. Missing data -> nothing changes (never guess).
* Home / Consumer Electronics / Addon1 are not vehicle plans and are never judged here.

Data used (all already read by S.D.I.R; nothing new is scraped)
---------------------------------------------------------------
* Starting mileage: Details 'lblOdometer' (Mileage_Label), else the vehicle odometer input
  (Mileage_Vehicle), else the sales-log Odometer column.
* Model year: sales-log Year column when it holds a 4-digit year, else decoded from the VIN
  (10th character = model-year code; 7th character letter = 2010+ cycle, digit = 1980-2009 cycle,
  and a decoded year more than 1 year after the sale year is moved back 30 years).
* Age = sale year - model year, where the sale year comes from the Details Effective Date, else
  the sales-log EffectiveDate / DateSoldTime, else today's year. A 2006 vehicle sold in 2026 is
  20 years old (eligible); a 2005 vehicle is 21 (not eligible).
* UPGRADE class (Class 14-17): coverage text contains 'Upgrade' (e.g. 'Autoplan 2 Upgrade'), or
  the sales-log VehicleClass is 14-17. Otherwise the vehicle is treated as Class 1-13.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from ck_a_mileage import mileage_digits
from ck_a_product import (
    ELIGIBILITY_NOTE_MARKER,
    FINDING_CRITICAL_INELIGIBLE,
    PRODUCT_FINDING_VIN_M2M,
    product_check_is_critical_ineligible,
    product_check_is_eligibility_note,
    is_consumer_electronics_plan,
    is_autoplan_5_plan,
    is_privatecompany_vsc_m2m_product,
    is_home_plan,
    is_addon1,
    normalize_text,
    vin_is_on_file,
    normalize_vin,
)

# ---------------------------------------------------------------------------------------------
# ELIGIBILITY LIMITS - the one place to update when the rate sheet changes.
# Starting-mileage maximums (miles, inclusive) and vehicle-age maximums (model years, inclusive).
# ---------------------------------------------------------------------------------------------
PLAN_ELIGIBILITY_LIMITS: dict[str, Any] = {
    # PrivateCompany2 VSC plans (36/48 month). Used to work out "eligible for ANY PrivateCompany2 VSC".
    "privatecompany2": {
        "standard": {  # Class 1-13
            "autoplan 3": 125_000,
            "autoplan 4": 150_000,
            "autoplan 2": 225_000,
            "autoplan 1": 225_000,
        },
        "upgrade": {  # Class 14-17 / UPGRADE
            "autoplan 3": 100_000,
            "autoplan 4": 120_000,
            "autoplan 2": 200_000,
            "autoplan 1": 200_000,
        },
    },
    # PrivateCompany VSC M2M coverages.
    "m2m": {
        "standard": {
            "autoplan 3": 165_000,
            "autoplan 4": 165_000,
            "autoplan 2": 240_000,
            "autoplan 1": 240_000,
        },
        "upgrade": {
            "autoplan 3": 100_000,
            "autoplan 4": 120_000,
            "autoplan 2": 200_000,
            "autoplan 1": 200_000,
        },
    },
    # Autoplan 5 and Autoplan 5 Plus (Owner 10/29: 275k, 25 years).
    "critical_max_miles": 275_000,
    "critical_max_model_years": 25,
    # Every VSC (PrivateCompany2 and M2M).
    "vsc_max_model_years": 20,
}

UPGRADE_VEHICLE_CLASSES = range(14, 18)  # Class 14-17

CRITICAL_INELIGIBLE_LABEL = "Autoplan 5 not eligible"

ELIGIBILITY_KEYS: tuple[str, ...] = (
    "PrivateCompany2_Eligible",
    "Eligibility_Mileage",
    "Eligibility_ModelYear",
    "Eligibility_ModelYear_Source",
    "Eligibility_Age",
    "Eligibility_Class",
    "Eligibility_Note",
)

# Coverage-name families, most specific first. Matched on the Details Coverage text.
_COVERAGE_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("autoplan 2", ("autoplan 2",)),
    ("autoplan 1", ("autoplan 1",)),
    ("autoplan 3", ("autoplan 3", "autoplan3")),
    ("autoplan 4", ("autoplan 4",)),
)

_VIN_YEAR_CODES = "ABCDEFGHJKLMNPRSTVWXY123456789"  # 1980..2009 (and +30 for 2010..2039)
_YEAR_RE = re.compile(r"\b(19[5-9]\d|20\d{2})\b")


def privatecompany2_any_max_miles(upgrade: bool) -> int:
    plans = PLAN_ELIGIBILITY_LIMITS["privatecompany2"]["upgrade" if upgrade else "standard"]
    return max(plans.values())


def coverage_family(coverage: str) -> str:
    key = " ".join(normalize_text(coverage).lower().split())
    for family, needles in _COVERAGE_FAMILIES:
        if any(n in key for n in needles):
            return family
    return ""


def m2m_max_miles(coverage: str, upgrade: bool) -> int | None:
    family = coverage_family(coverage)
    if not family:
        return None
    return PLAN_ELIGIBILITY_LIMITS["m2m"]["upgrade" if upgrade else "standard"].get(family)


def decode_vin_model_year(vin: str, sale_year: int | None = None) -> int | None:
    """Model year from a 17-character VIN (10th char), or None when it cannot be decoded."""
    text = normalize_vin(vin)
    if len(text) != 17 or not re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", text):
        return None
    code = text[9]
    if code not in _VIN_YEAR_CODES:
        return None
    year = 1980 + _VIN_YEAR_CODES.index(code)
    if text[6].isalpha():
        year += 30
    ref = sale_year or date.today().year
    while year > ref + 1:
        year -= 30
    return year if year >= 1980 else None


def _year_from_text(value: Any) -> int | None:
    match = _YEAR_RE.search(str(value or ""))
    return int(match.group(1)) if match else None


def sale_year_for(effective_live: str = "", record: dict[str, Any] | None = None) -> int:
    rec = record or {}
    for value in (effective_live, rec.get("EffectiveDate"), rec.get("DateSoldTime")):
        year = _year_from_text(value)
        if year:
            return year
    return date.today().year


def model_year_for(
    vin: str, record: dict[str, Any] | None = None, sale_year: int | None = None
) -> tuple[int | None, str]:
    rec = record or {}
    raw = normalize_text(rec.get("Year"))
    if re.fullmatch(r"(19|20)\d{2}", raw):
        return int(raw), "sales log Year"
    year = decode_vin_model_year(vin, sale_year) if vin_is_on_file(vin) else None
    if year:
        return year, "VIN"
    return None, ""


def is_upgrade_vehicle(coverage: str = "", record: dict[str, Any] | None = None) -> tuple[bool, str]:
    if "upgrade" in normalize_text(coverage).lower():
        return True, "UPGRADE (coverage)"
    raw = re.sub(r"\D", "", str((record or {}).get("VehicleClass") or ""))
    if raw:
        cls = int(raw)
        if cls in UPGRADE_VEHICLE_CLASSES:
            return True, f"Class {cls}"
        return False, f"Class {cls}"
    return False, "Class 1-13 (assumed)"


def starting_mileage_for(
    mileage_label: str = "", mileage_vehicle: str = "", record: dict[str, Any] | None = None
) -> int | None:
    for raw in (mileage_label, mileage_vehicle, (record or {}).get("Odometer")):
        digits = mileage_digits(str(raw or ""))
        if digits:
            return int(digits)
    return None


def _is_non_vehicle(product: str, coverage: str) -> bool:
    if is_autoplan_5_plan(product, coverage):
        return False
    return (
        is_addon1(product, coverage)
        or is_home_plan(product, coverage)
        or is_consumer_electronics_plan(product, coverage)
    )


def evaluate_privatecompany2_eligibility(
    *,
    product: str,
    coverage: str = "",
    vin: str = "",
    mileage_label: str = "",
    mileage_vehicle: str = "",
    effective_live: str = "",
    record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Facts + decision. PrivateCompany2_Eligible is 'True', 'False', 'Unknown', or '' (non-vehicle plan)."""
    out: dict[str, Any] = {k: "" for k in ELIGIBILITY_KEYS}
    out["_reasons"] = []
    out["_critical_over"] = []
    out["_coverage_plan_correct"] = False
    if _is_non_vehicle(product, coverage) or not normalize_text(product):
        return out

    sale_year = sale_year_for(effective_live, record)
    miles = starting_mileage_for(mileage_label, mileage_vehicle, record)
    model_year, year_source = model_year_for(vin, record, sale_year)
    age = (sale_year - model_year) if model_year else None
    upgrade, class_text = is_upgrade_vehicle(coverage, record)

    out["Eligibility_Mileage"] = f"{miles:,}" if miles is not None else ""
    out["Eligibility_ModelYear"] = str(model_year or "")
    out["Eligibility_ModelYear_Source"] = year_source
    out["Eligibility_Age"] = "" if age is None else str(age)
    out["Eligibility_Class"] = class_text

    privatecompany2_miles = privatecompany2_any_max_miles(upgrade)
    vsc_years = PLAN_ELIGIBILITY_LIMITS["vsc_max_model_years"]
    reasons: list[str] = []
    if miles is not None and miles > privatecompany2_miles:
        reasons.append(f"high mileage {miles:,} > {privatecompany2_miles:,}")
    if age is not None and age > vsc_years:
        reasons.append(f"vehicle age {age} yrs ({model_year}) > {vsc_years}")
    out["_reasons"] = reasons
    if reasons:
        out["PrivateCompany2_Eligible"] = "False"
    elif miles is not None and age is not None:
        out["PrivateCompany2_Eligible"] = "True"
    else:
        out["PrivateCompany2_Eligible"] = "Unknown"

    if is_autoplan_5_plan(product, coverage):
        cc_miles = PLAN_ELIGIBILITY_LIMITS["critical_max_miles"]
        cc_years = PLAN_ELIGIBILITY_LIMITS["critical_max_model_years"]
        over: list[str] = []
        if miles is not None and miles > cc_miles:
            over.append(f"over {cc_miles:,} miles ({miles:,})")
        if age is not None and age > cc_years:
            over.append(f"over {cc_years} model years ({model_year}, {age} yrs)")
        out["_critical_over"] = over
        if not over and reasons:
            out["_coverage_plan_correct"] = True
    elif is_privatecompany_vsc_m2m_product(product) and reasons:
        m2m_miles = m2m_max_miles(coverage, upgrade)
        within_miles = m2m_miles is not None and miles is not None and miles <= m2m_miles
        within_age = age is None or age <= vsc_years
        if within_miles and within_age:
            out["_coverage_plan_correct"] = True

    if out["_coverage_plan_correct"]:
        head = "High mileage" if miles is not None and miles > privatecompany2_miles else "Vehicle age"
        if len(reasons) > 1:
            head = "High mileage/age"
        out["Eligibility_Note"] = f"{head} - {ELIGIBILITY_NOTE_MARKER} ({'; '.join(reasons)})"
    return out


def apply_privatecompany2_eligibility_rule(
    verdict: dict[str, str],
    *,
    product: str,
    coverage: str = "",
    vin: str = "",
    mileage_label: str = "",
    mileage_vehicle: str = "",
    effective_live: str = "",
    record: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Adjust the CK-A-04/05 product verdict for the PrivateCompany2 eligibility rule."""
    facts = evaluate_privatecompany2_eligibility(
        product=product,
        coverage=coverage,
        vin=vin,
        mileage_label=mileage_label,
        mileage_vehicle=mileage_vehicle,
        effective_live=effective_live,
        record=record,
    )
    out = dict(verdict)
    for key in ELIGIBILITY_KEYS:
        out[key] = facts.get(key, "")
    if facts["_critical_over"]:
        out["Product_Result"] = "Incorrect"
        out["Product_Finding"] = f"{FINDING_CRITICAL_INELIGIBLE} - {'; '.join(facts['_critical_over'])}"
        out["Product_Detail"] = normalize_text(product)
        return out
    if facts["_coverage_plan_correct"]:
        if str(out.get("Product_Finding") or "") == PRODUCT_FINDING_VIN_M2M:
            out["Product_Result"] = "OK"
            out["Product_Finding"] = ""
        out["Product_Detail"] = facts["Eligibility_Note"]
    return out



__all__ = [
    "PLAN_ELIGIBILITY_LIMITS",
    "ELIGIBILITY_NOTE_MARKER",
    "FINDING_CRITICAL_INELIGIBLE",
    "CRITICAL_INELIGIBLE_LABEL",
    "apply_privatecompany2_eligibility_rule",
    "evaluate_privatecompany2_eligibility",
    "decode_vin_model_year",
    "product_check_is_critical_ineligible",
    "product_check_is_eligibility_note",
]
