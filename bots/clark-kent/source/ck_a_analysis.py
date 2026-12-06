"""CK-A Run_Analysis — read-only quality checks after CK-1 policy open."""
from __future__ import annotations

import logging
from typing import Any, Callable

from selenium.webdriver.support.ui import WebDriverWait

from ck_a_address import (
    evaluate_address_with_verifiers,
    export_address_from_row,
    parse_live_address,
    read_address_fields,
)
from ck_a_email import read_contact_link, run_ck_a_contact_checks
from ck_a_recording import (
    RECORDING_FINDING_CONTACT_UNAVAILABLE,
    evaluate_recording_match,
    get_recording_cache,
    read_phones_from_details,
)
from ck_a_first_pmt import read_effective_date, run_ck_a_first_pmt_check
from ck_a_mileage import run_ck_a_mileage_check
from ck_a_payments import read_details_cost_bundle, scrape_down_payment_totals
from ck_a_pricing import evaluate_pricing_review
from ck_a_term import run_ck_a_term_check
from ck_a_ach import run_ck_a_ach_check
from ck_a_product import read_loan_id_live, run_ck_a_product_check
from ck_a_eligibility import apply_privatecompany2_eligibility_rule
from ck_a_status import run_ck_a_contract_status_check
from ck_a_vin import run_ck_a_vin_check

logger = logging.getLogger(__name__)

READ_AGENT_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const agent = document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView_txtUser');
const soldBy = document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView_txtSoldByUser');
return {
  agent: agent ? norm(agent.value || agent.textContent) : '',
  sold_by: soldBy ? norm(soldBy.value || soldBy.textContent) : '',
};
"""


def read_agent_fields(driver) -> dict[str, str]:
    data = driver.execute_script(READ_AGENT_JS) or {}
    return {
        "Agent_Live": (data.get("agent") or "").strip(),
        "SoldBy_Live": (data.get("sold_by") or "").strip(),
    }


def _contact_unavailable_verdict(exc: Exception) -> dict[str, str]:
    recording_warning = (
        f"{RECORDING_FINDING_CONTACT_UNAVAILABLE} ({type(exc).__name__})"
    )
    return {
        "Email_Live": "",
        "Email_ValidateAction": "",
        "Email_PrivateCompany1Message": "",
        "Email_Result": "Unknown",
        "Email_Finding": "",
        "Email_Error": f"{type(exc).__name__}: {exc}".strip().rstrip(":"),
        "Contact_Name": "",
        "Phone_Live": "",
        "Phone2_Live": "",
        "Recording_Result": "Unknown",
        "Recording_Finding": recording_warning,
        "Recording_Check": recording_warning,
    }


def _rollup_overall(checks: list[dict[str, str]]) -> tuple[str, str]:
    findings: list[str] = []
    for check in checks:
        result = (check.get("result") or "").strip()
        finding = (check.get("finding") or "").strip()
        if result == "Incorrect" and finding:
            findings.append(finding)
    unique = list(dict.fromkeys(findings))
    if unique:
        return "Incorrect", "; ".join(unique)
    if any((c.get("result") or "") == "Unknown" for c in checks):
        return "Unknown", ""
    return "OK", ""


def run_ck_a_analysis(
    driver,
    record: dict[str, str],
    *,
    quote_id: str = "",
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run CK-A checks after CK-1 — Details + Contact, then Financing / Payments."""
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    qid = quote_id or str(record.get("QuoteId") or record.get("quote_id") or "").strip()
    wait = WebDriverWait(driver, 45)

    _log(f"CK-A analysis start quote={qid}")

    agents = read_agent_fields(driver)
    status_verdict = run_ck_a_contract_status_check(driver, log_fn=_log)
    effective_live = read_effective_date(driver)
    cost_bundle = read_details_cost_bundle(driver)
    pricing_verdict = evaluate_pricing_review(
        cost_bundle.get("FinancePayment_Live", ""),
        cost_bundle.get("TotalCost_Live", ""),
    )
    # v1.8.240 - mileage only on vehicle plans; Home / Consumer Electronics are skipped (no flag).
    mileage_verdict = run_ck_a_mileage_check(
        driver,
        log_fn=_log,
        product_live=cost_bundle.get("Product_Live", ""),
        coverage_live=cost_bundle.get("Coverage_Live", ""),
        record=record,
    )
    _log(f"CK-A-09 Effective Date (Details)={effective_live!r}")
    _log(
        f"CK-A Details cost bundle total={cost_bundle.get('TotalCost_Live')!r} "
        f"finance_pmt={cost_bundle.get('FinancePayment_Live')!r} "
        f"down_pmt={cost_bundle.get('DownPmtAmount_Live')!r} "
        f"product={cost_bundle.get('Product_Live')!r} "
        f"coverage={cost_bundle.get('Coverage_Live')!r} "
        f"pricing={pricing_verdict.get('Pricing_Result')!r}"
    )

    # Contact before VIN popup — vehicle modal/extra windows break the name click.
    policy_phones = read_phones_from_details(driver)
    try:
        contact_link = read_contact_link(driver)
    except Exception:
        contact_link = {"href": "", "name": ""}
    policy_url = str(getattr(driver, "current_url", "") or "").strip()
    _log(
        f"CK-A — opening contact for email + recording "
        f"name={contact_link.get('name')!r} href={contact_link.get('href')!r}"
    )
    try:
        email_verdict = run_ck_a_contact_checks(
            driver,
            WebDriverWait(driver, 20),
            recording_cache=get_recording_cache(),
            product_live=cost_bundle.get("Product_Live", ""),
            coverage_live=cost_bundle.get("Coverage_Live", ""),
            contact_href=contact_link.get("href") or "",
            contact_name=contact_link.get("name") or "",
        )
    except Exception as exc:  # noqa: BLE001 - one flaky check must not void the row
        _log(f"CK-A-07/11 contact checks unavailable ({type(exc).__name__}) - continuing")
        email_verdict = _contact_unavailable_verdict(exc)
        p1 = str(policy_phones.get("Phone1_Live") or "").strip()
        p2 = str(policy_phones.get("Phone2_Live") or "").strip()
        if p1 or p2:
            email_verdict.update(
                evaluate_recording_match(
                    p1,
                    get_recording_cache(),
                    phone2_live=p2,
                    product=cost_bundle.get("Product_Live", ""),
                    coverage=cost_bundle.get("Coverage_Live", ""),
                )
            )
            email_verdict["Telephone_Live"] = p1
            email_verdict["AlternatePhone_Live"] = p2

    _log("CK-A — returning to policy after contact")
    from payment_core import POLICY_URL, _wait_policy_ready

    driver.get(policy_url or POLICY_URL.format(quote_id=qid))
    _wait_policy_ready(driver)

    raw_address = read_address_fields(driver)
    live_address = parse_live_address(raw_address)
    export_address = export_address_from_row(record)
    apt_hint = str(
        record.get("Apt/Suite/Unit")
        or record.get("Apt/Suit/Unit")
        or record.get("Apt")
        or ""
    ).strip()
    address_verdict = evaluate_address_with_verifiers(
        export_address,
        live_address,
        apt_hint=apt_hint,
        log_fn=_log,
    )
    # Persist parsed live parts for COMPLETE (New Conversion–style columns).
    address_verdict["Address_Street"] = str(live_address.get("street") or "").strip()
    address_verdict["Address_Unit"] = str(live_address.get("address_line2") or "").strip()
    address_verdict["Address_City"] = str(live_address.get("city") or "").strip()
    address_verdict["Address_State"] = str(live_address.get("state") or "").strip()
    address_verdict["Address_Zip"] = str(live_address.get("postal_code") or "").strip()

    _log("CK-A-13 VIN — vehicle popup on Details")
    vin_verdict = run_ck_a_vin_check(
        driver,
        wait,
        product_live=cost_bundle.get("Product_Live", ""),
        coverage_live=cost_bundle.get("Coverage_Live", ""),
        contract_status=status_verdict.get("ContractStatus_Live", ""),
        log_fn=_log,
    )

    _log("CK-A-04 loan ID — opening Financing tab")
    loan_id_live, _loan_code = read_loan_id_live(driver)

    _log("CK-A-09 First Pmt — on Financing tab")
    first_pmt_verdict = run_ck_a_first_pmt_check(
        driver,
        effective_date=effective_live,
        log_fn=_log,
    )

    term_export = str(record.get("Term") or record.get("term") or "").strip()
    _log("CK-A term — Finance Months on Financing tab")
    term_verdict = run_ck_a_term_check(
        driver,
        product_live=cost_bundle.get("Product_Live", ""),
        coverage_live=cost_bundle.get("Coverage_Live", ""),
        term_export=term_export,
        log_fn=_log,
    )

    _log("CK-A-12 ACH payment method check")
    try:
        ach_verdict = run_ck_a_ach_check(driver, log_fn=_log)
    except Exception as exc:  # noqa: BLE001
        _log(f"CK-A-12 ACH check unavailable ({type(exc).__name__}) - continuing")
        ach_verdict = {
            "ACH_Result": "Unknown",
            "ACH_Finding": f"{type(exc).__name__}: {exc}".strip().rstrip(":"),
            "ACH_Check": "",
            "CC_Result": "Unknown",
            "CC_Finding": "",
            "CC_Check": "",
        }

    _log("CK-A-04/05 product match (Coverage/Product pre-read from Details)")
    product_verdict = run_ck_a_product_check(
        driver,
        record,
        coverage_live=cost_bundle.get("Coverage_Live", ""),
        product_live=cost_bundle.get("Product_Live", ""),
        loan_id_live=loan_id_live,
        vin_live=vin_verdict.get("VIN_Live", ""),
        log_fn=_log,
    )
    # v1.8.242 (Owner 10/29) - high-mileage / older vehicles that no PrivateCompany2 VSC can cover are
    # correct on Autoplan 5 / Autoplan 5 Plus / an M2M VSC within its own limit;
    # Autoplan 5 over 275,000 miles or 25 model years is flagged. See ck_a_eligibility.py.
    try:
        product_verdict = apply_privatecompany2_eligibility_rule(
            product_verdict,
            product=cost_bundle.get("Product_Live", "") or product_verdict.get("Product_Live", ""),
            coverage=cost_bundle.get("Coverage_Live", "") or product_verdict.get("Coverage_Live", ""),
            vin=vin_verdict.get("VIN_Live", ""),
            mileage_label=mileage_verdict.get("Mileage_Label", ""),
            mileage_vehicle=mileage_verdict.get("Mileage_Vehicle", ""),
            effective_live=str(effective_live or ""),
            record=record,
        )
        _log(
            f"CK-A PrivateCompany2 eligibility eligible={product_verdict.get('PrivateCompany2_Eligible')!r} "
            f"miles={product_verdict.get('Eligibility_Mileage')!r} "
            f"year={product_verdict.get('Eligibility_ModelYear')!r} "
            f"({product_verdict.get('Eligibility_ModelYear_Source')!r}) "
            f"class={product_verdict.get('Eligibility_Class')!r} "
            f"result={product_verdict.get('Product_Result')!r} "
            f"note={product_verdict.get('Eligibility_Note')!r}"
        )
    except Exception as exc:  # noqa: BLE001 - never void the row over the eligibility check
        _log(f"CK-A PrivateCompany2 eligibility unavailable ({type(exc).__name__}: {exc}) - continuing")

    payments_verdict = scrape_down_payment_totals(
        driver,
        total_cost_live=cost_bundle.get("TotalCost_Live", ""),
        down_pmt_amount_live=cost_bundle.get("DownPmtAmount_Live", ""),
        product_live=cost_bundle.get("Product_Live")
        or product_verdict.get("Product_Live", ""),
        log_fn=_log,
    )

    checks = [
        {
            "result": first_pmt_verdict.get("FirstPmt_Result", ""),
            "finding": first_pmt_verdict.get("FirstPmt_Finding", ""),
        },
        {
            "result": term_verdict.get("Term_Result", ""),
            "finding": term_verdict.get("Term_Finding", ""),
        },
        {
            "result": address_verdict.get("Address_Result", ""),
            "finding": address_verdict.get("Address_Finding", ""),
        },
        {
            "result": ach_verdict.get("ACH_Result", ""),
            "finding": ach_verdict.get("ACH_Finding", ""),
        },
        {
            "result": ach_verdict.get("CC_Result", ""),
            "finding": ach_verdict.get("CC_Finding", ""),
        },
        {
            "result": product_verdict.get("Product_Result", ""),
            "finding": product_verdict.get("Product_Finding", ""),
        },
        {
            "result": vin_verdict.get("VIN_Result", ""),
            "finding": vin_verdict.get("VIN_Finding", ""),
        },
        {
            "result": payments_verdict.get("MonthlyCost_Result", ""),
            "finding": payments_verdict.get("MonthlyCost_Finding", ""),
        },
        {
            "result": pricing_verdict.get("Pricing_Result", ""),
            "finding": pricing_verdict.get("Pricing_Finding", ""),
        },
        {
            "result": mileage_verdict.get("Mileage_Result", ""),
            "finding": mileage_verdict.get("Mileage_Finding", ""),
        },
        {
            "result": mileage_verdict.get("Mileage_Check_Result", ""),
            "finding": mileage_verdict.get("Mileage_Check_Finding", ""),
        },
        {
            "result": email_verdict.get("Email_Result", ""),
            "finding": email_verdict.get("Email_Finding", ""),
        },
        {
            "result": email_verdict.get("Recording_Result", ""),
            "finding": email_verdict.get("Recording_Finding", ""),
        },
    ]
    overall, findings = _rollup_overall(checks)

    out: dict[str, Any] = {
        "status": "success",
        "quote_id": qid,
        **agents,
        **status_verdict,
        **mileage_verdict,
        **vin_verdict,
        **first_pmt_verdict,
        **term_verdict,
        **ach_verdict,
        **{k: v for k, v in address_verdict.items() if not k.endswith("_parsed")},
        **product_verdict,
        **payments_verdict,
        **pricing_verdict,
        **email_verdict,
        "Analysis_Overall": overall,
        "Analysis_Findings": findings,
        "ck_a_outcome": f"done — {overall}" if overall else "done",
    }
    # Prefer cost-bundle Coverage if product path somehow blank.
    if not out.get("Coverage_Live"):
        out["Coverage_Live"] = cost_bundle.get("Coverage_Live", "")
    if not out.get("Product_Live"):
        out["Product_Live"] = cost_bundle.get("Product_Live", "")
    _log(f"CK-A complete quote={qid} overall={overall} findings={findings!r}")
    return out
