"""CK-A-11 — match CRM Phone1/Phone2 against PrivateCompany7 recording cache."""
from __future__ import annotations

import re
from typing import Any

from ck_a_privatecompany7 import load_recording_cache, normalize_phone_key

# PrivateCompany1 Contact DetailsFormView — UI labels: Telephone number / Alternate number.
PHONE1_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtPhone1"
PHONE2_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtPhone2"
DETAILS_TELEPHONE_LABEL = "Telephone number"
DETAILS_ALTERNATE_LABEL = "Alternate number"

RECORDING_FINDING_MISSING = "Missing recording"
RECORDING_FINDING_NO_PHONE = "Phone missing on contact"
RECORDING_FINDING_PRIVATECOMPANY7_SKIPPED = "PrivateCompany7 cache unavailable"
RECORDING_FINDING_PRIVATECOMPANY7_ERROR = "PrivateCompany7 fetch failed"
RECORDING_FINDING_CONTACT_UNAVAILABLE = (
    "Recording check unavailable — contact navigation failed"
)


def _read_phone_field(driver, element_id: str) -> str:
    return str(
        driver.execute_script(
            """
            function norm(s) {
              return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
            }
            const el = document.getElementById(arguments[0]);
            return el ? norm(el.value || el.getAttribute('value') || el.textContent) : '';
            """,
            element_id,
        )
        or ""
    ).strip()


def read_phones_from_details(driver) -> dict[str, str]:
    """Return live Telephone number (Phone1) and Alternate number (Phone2) from DetailsFormView."""
    phone1 = _read_phone_field(driver, PHONE1_INPUT_ID)
    phone2 = _read_phone_field(driver, PHONE2_INPUT_ID)
    return {
        "Phone1_Live": phone1,
        "Phone2_Live": phone2,
        "Telephone_Live": phone1,
        "AlternatePhone_Live": phone2,
    }


def read_phones_from_contact(driver) -> dict[str, str]:
    """Backward-compatible alias — same fields on contact.aspx DetailsFormView."""
    return read_phones_from_details(driver)


def read_phone_from_contact(driver) -> str:
    """Primary phone only — backward compatible."""
    return read_phones_from_details(driver).get("Phone1_Live") or ""


def _match_detail(hit: dict[str, Any], *, via_phone2: bool = False) -> str:
    duration = int(hit.get("duration") or 0)
    ts = str(hit.get("timestamp") or "").strip()
    detail = f"Matched {duration}s call"
    if ts:
        detail += f" @ {ts}"
    if via_phone2:
        detail += " (Phone2)"
    return detail


# Metal plans (plan name contains one of these whole words) do not require a recording.
# Owner, 2026-11-17: "it would only be plans that have level 1, level 2, level 3 and level 4 in their name".
_METAL_PLAN_WORDS_RE = re.compile(r"\b(level 1|level 2|level 3|level 4)\b", re.IGNORECASE)


def is_metal_plan(product: str = "", coverage: str = "") -> bool:
    """True when the plan name has Level 1 / Level 2 / Level 3 / Level 4 as a whole word."""
    return any(_METAL_PLAN_WORDS_RE.search(str(text or "")) for text in (coverage, product))


def recording_check_exempt(product: str = "", coverage: str = "") -> bool:
    """Addon1 and metal (Level 1 / Level 2 / Level 3 / Level 4) plans do not require a PrivateCompany7 call recording."""
    from ck_a_product import is_addon1

    return is_addon1(product, coverage) or is_metal_plan(product, coverage)


def _recording_skipped_verdict(
    phone1: str,
    phone2: str,
) -> dict[str, str]:
    display_phone = phone1
    if phone1 and phone2 and phone1 != phone2:
        display_phone = f"{phone1} · {phone2}"
    elif not phone1:
        display_phone = phone2
    return {
        "Phone_Live": phone1 or phone2,
        "Phone2_Live": phone2,
        "Recording_Result": "OK",
        "Recording_Finding": "",
        "Recording_Check": "",
    }


def evaluate_recording_match(
    phone_live: str,
    recording_cache: dict[str, Any] | None = None,
    *,
    phone2_live: str = "",
    product: str = "",
    coverage: str = "",
) -> dict[str, str]:
    phone1 = str(phone_live or "").strip()
    phone2 = str(phone2_live or "").strip()
    if recording_check_exempt(product, coverage):
        return _recording_skipped_verdict(phone1, phone2)

    cache = recording_cache if recording_cache is not None else load_recording_cache()
    phones = cache.get("phones") if isinstance(cache, dict) else {}
    if not isinstance(phones, dict):
        phones = {}

    display_phone = phone1
    if phone1 and phone2 and phone1 != phone2:
        display_phone = f"{phone1} · {phone2}"
    elif not phone1:
        display_phone = phone2

    if not phone1 and not phone2:
        return {
            "Phone_Live": "",
            "Phone2_Live": "",
            "Recording_Result": "N/A",
            "Recording_Finding": RECORDING_FINDING_NO_PHONE,
            "Recording_Check": RECORDING_FINDING_NO_PHONE,
        }

    if cache.get("skipped"):
        msg = RECORDING_FINDING_PRIVATECOMPANY7_SKIPPED
        skipped = cache.get("skipped")
        if skipped not in (True, "privatecompany7_not_configured"):
            msg = f"{RECORDING_FINDING_PRIVATECOMPANY7_SKIPPED} — {skipped}"
        return {
            "Phone_Live": phone1 or phone2,
            "Phone2_Live": phone2,
            "Recording_Result": "Unknown",
            "Recording_Finding": msg,
            "Recording_Check": msg,
        }

    if cache.get("error"):
        return {
            "Phone_Live": phone1 or phone2,
            "Phone2_Live": phone2,
            "Recording_Result": "Unknown",
            "Recording_Finding": RECORDING_FINDING_PRIVATECOMPANY7_ERROR,
            "Recording_Check": RECORDING_FINDING_PRIVATECOMPANY7_ERROR,
        }

    if not phones and cache.get("loaded") is not True:
        return {
            "Phone_Live": phone1 or phone2,
            "Phone2_Live": phone2,
            "Recording_Result": "Unknown",
            "Recording_Finding": RECORDING_FINDING_PRIVATECOMPANY7_SKIPPED,
            "Recording_Check": RECORDING_FINDING_PRIVATECOMPANY7_SKIPPED,
        }

    candidates: list[tuple[str, bool]] = []
    if phone1:
        candidates.append((phone1, False))
    if phone2:
        key2 = normalize_phone_key(phone2)
        key1 = normalize_phone_key(phone1) if phone1 else ""
        if key2 and key2 != key1:
            candidates.append((phone2, True))

    for raw, via_phone2 in candidates:
        key = normalize_phone_key(raw)
        hit = phones.get(key) if key else None
        if hit:
            return {
                "Phone_Live": phone1 or phone2,
                "Phone2_Live": phone2,
                "Recording_Result": "OK",
                "Recording_Finding": "",
                "Recording_Check": _match_detail(hit, via_phone2=via_phone2),
            }

    return {
        "Phone_Live": phone1 or phone2,
        "Phone2_Live": phone2,
        "Recording_Result": "Incorrect",
        "Recording_Finding": RECORDING_FINDING_MISSING,
        "Recording_Check": RECORDING_FINDING_MISSING,
    }


def get_recording_cache() -> dict[str, Any]:
    return load_recording_cache()

_ROLLUP_RESULT_FINDING_KEYS: tuple[tuple[str, str], ...] = (
    ("FirstPmt_Result", "FirstPmt_Finding"),
    ("Term_Result", "Term_Finding"),
    ("Address_Result", "Address_Finding"),
    ("ACH_Result", "ACH_Finding"),
    ("CC_Result", "CC_Finding"),
    ("Product_Result", "Product_Finding"),
    ("VIN_Result", "VIN_Finding"),
    ("MonthlyCost_Result", "MonthlyCost_Finding"),
    ("Pricing_Result", "Pricing_Finding"),
    ("Mileage_Result", "Mileage_Finding"),
    ("Mileage_Check_Result", "Mileage_Check_Finding"),
    ("Email_Result", "Email_Finding"),
    ("Recording_Result", "Recording_Finding"),
)


def _rollup_row_overall(row: dict[str, Any]) -> tuple[str, str]:
    """Rebuild Analysis_Overall / Analysis_Findings after re-scoring recordings."""
    findings: list[str] = []
    any_unknown = False
    for result_key, finding_key in _ROLLUP_RESULT_FINDING_KEYS:
        result = str(row.get(result_key) or "").strip()
        finding = str(row.get(finding_key) or "").strip()
        if result == "Incorrect" and finding:
            findings.append(finding)
        if result == "Unknown":
            any_unknown = True
    unique = list(dict.fromkeys(findings))
    if unique:
        return "Incorrect", "; ".join(unique)
    if any_unknown:
        return "Unknown", ""
    return "OK", ""


def _row_phones_for_recording(row: dict[str, Any]) -> tuple[str, str]:
    p1 = str(
        row.get("Phone_Live")
        or row.get("Telephone_Live")
        or row.get("Phone1_Live")
        or ""
    ).strip()
    p2 = str(
        row.get("Phone2_Live") or row.get("AlternatePhone_Live") or ""
    ).strip()
    return p1, p2


def _row_looks_like_analysis(row: dict[str, Any]) -> bool:
    if str(row.get("Analysis_Overall") or row.get("ck_a_outcome") or "").strip():
        return True
    if "CK-A" in str(row.get("steps_run") or row.get("StepsRun") or ""):
        return True
    if str(row.get("Recording_Result") or row.get("Recording_Check") or "").strip():
        return True
    return False


def apply_recording_cache_to_results(
    results: list[dict[str, Any]] | None,
    recording_cache: dict[str, Any] | None,
) -> int:
    """Re-score Recording_* on analysis rows from a PrivateCompany7 cache. Returns rows changed."""
    if not results or not isinstance(recording_cache, dict):
        return 0
    updated = 0
    for row in results:
        if not isinstance(row, dict) or not _row_looks_like_analysis(row):
            continue
        p1, p2 = _row_phones_for_recording(row)
        product = str(row.get("Product_Live") or row.get("Product Name") or "").strip()
        coverage = str(row.get("Coverage_Live") or row.get("Coverage") or "").strip()
        verdict = evaluate_recording_match(
            p1,
            recording_cache,
            phone2_live=p2,
            product=product,
            coverage=coverage,
        )
        changed = False
        for key, value in verdict.items():
            if str(row.get(key) or "") != str(value or ""):
                changed = True
            row[key] = value
        overall, findings = _rollup_row_overall(row)
        if str(row.get("Analysis_Overall") or "") != overall:
            changed = True
            row["Analysis_Overall"] = overall
        if str(row.get("Analysis_Findings") or "") != findings:
            changed = True
            row["Analysis_Findings"] = findings
        if overall:
            outcome = f"done ? {overall}"
            if str(row.get("ck_a_outcome") or "") != outcome:
                changed = True
                row["ck_a_outcome"] = outcome
        if changed:
            updated += 1
    return updated

