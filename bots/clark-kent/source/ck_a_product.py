"""CK-A-04 / CK-A-05 — loan ID finance class + product match (read-only)."""
from __future__ import annotations

import re
from typing import Any

LOAN_ID_ACCOUNT_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_TextBox2"
PRODUCT_INPUT_IDS = (
    "ctl00_ContentPlaceHolder1_DetailsFormView_txtProduct",
    "ctl00_ContentPlaceHolder1_DetailsFormView_lblProduct",
)
COVERAGE_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtCoverage"

PRODUCT_FINDING_WRONG = "Wrong Coverage selected at time of sale"
PRODUCT_FINDING_ADDON1_LOAN = "Addon1 policy should not have a loan ID"
PRODUCT_FINDING_PRIVATECOMPANY2_PRIVATECOMPANY3 = "PrivateCompany2 VSC sale has PrivateCompany3 loan ID"
PRODUCT_FINDING_PRIVATECOMPANY2_PAIR = "PrivateCompany2 VSC product requires 36/48 month coverage"
PRODUCT_FINDING_VIN_M2M = "VIN on file — M2M plan not allowed"
# v1.8.242 - PrivateCompany2 VSC eligibility (see ck_a_eligibility.py).
ELIGIBILITY_NOTE_MARKER = "not PrivateCompany2 VSC eligible; coverage plan correct"
FINDING_CRITICAL_INELIGIBLE = "Autoplan 5 not eligible"

FINANCE_PRIVATECOMPANY2 = "PrivateCompany2"
FINANCE_PRIVATECOMPANY3 = "PrivateCompany3"
FINANCE_EB = "PrivateCompany"
FINANCE_UNCLASSIFIED = "unclassified"

_PRIVATECOMPANY2_TERM_COVERAGE_RE = re.compile(r"\b(36|48)\s*month", re.I)

READ_PRODUCT_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const ids = arguments[0];
for (const id of ids) {
  const el = document.getElementById(id);
  if (!el) continue;
  const text = norm(el.value || el.innerText || el.textContent);
  if (text) return { product: text, source_id: id };
}
const root = document.getElementById('ctl00_ContentPlaceHolder1_DetailsFormView') || document.body;
const blob = norm(root.innerText || root.textContent || '');
const m = blob.match(/Product:\\s*([^\\n|]+)/i);
return { product: m ? norm(m[1]) : '', source_id: m ? 'details-text-product' : '' };
"""


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def normalize_product_key(value: Any) -> str:
    return normalize_text(value).lower()


def loan_digits(loan_id: str) -> str:
    return re.sub(r"\D", "", str(loan_id or ""))


def normalize_vin(raw: str) -> str:
    return re.sub(r"\s+", "", str(raw or "").strip().upper())


_PENDING_VIN_RE = re.compile(r"pending\s*vin", re.I)


def vin_is_on_file(raw: str) -> bool:
    """True when the vehicle VIN field holds a real VIN — not blank or 'pending VIN'."""
    text = str(raw or "").strip()
    if not text or _PENDING_VIN_RE.search(text):
        return False
    return bool(normalize_vin(text))


def status_is_pending_vin(status: str) -> bool:
    """True when contract Status is Pending VIN (VIN may still be on the vehicle)."""
    return bool(_PENDING_VIN_RE.search(str(status or "").strip()))


def is_privatecompany_vsc_m2m_product(product: str) -> bool:
    """True only for PrivateCompany VSC M2M — not Yearly, Home, Consumer Electronics, etc."""
    if is_consumer_electronics_plan(product) or is_autoplan_5_plan(product):
        return False
    key = normalize_product_key(product)
    if not key:
        return False
    if "yearly" in key:
        return False
    if "privatecompany vsc" in key and "m2m" in key:
        return True
    return key == "privatecompany vsc m2m" or key.startswith("privatecompany vsc m2m")


def apply_vin_m2m_product_rule(
    verdict: dict[str, str],
    *,
    vin_live: str,
    product_live: str,
    coverage_live: str = "",
) -> dict[str, str]:
    """VIN on file + PrivateCompany VSC M2M → Product wrong (sole Prod Wrong rule for now)."""
    if is_separate_program_plan(product_live, coverage_live):
        return verdict
    vin = normalize_vin(vin_live)
    if not vin:
        return verdict
    if not is_privatecompany_vsc_m2m_product(product_live):
        return verdict
    out = dict(verdict)
    out["Product_Result"] = "Incorrect"
    out["Product_Finding"] = PRODUCT_FINDING_VIN_M2M
    out["Product_Detail"] = f"VIN {vin} + {normalize_text(product_live)}"
    return out


def classify_finance_company(loan_id: str) -> tuple[str, str]:
    """Return (finance_group, digit_count_label). Blank loan → PrivateCompany."""
    digits = loan_digits(loan_id)
    if not digits:
        return FINANCE_EB, ""
    if len(digits) == 6:
        return FINANCE_PRIVATECOMPANY2, digits
    if len(digits) == 8:
        return FINANCE_PRIVATECOMPANY3, digits
    return FINANCE_UNCLASSIFIED, digits


def product_family(product: str) -> str:
    key = normalize_product_key(product)
    if not key:
        return ""
    if "privatecompany2" in key and "vsc" in key:
        return "privatecompany2_vsc"
    if key == "privatecompany auto" or key.startswith("privatecompany auto"):
        return "privatecompany_auto"
    if "m2m" in key:
        return "privatecompany_vsc_m2m"
    if "addon1" in key:
        return "addon1"
    if "privatecompany vsc" in key or key == "privatecompany vsc":
        return "privatecompany_vsc_metal"
    if "privatecompany home" in key:
        return "privatecompany_home"
    return key


def is_addon1(product: str, coverage: str = "") -> bool:
    for text in (product, coverage):
        if "addon1" in normalize_product_key(text):
            return True
    return False


def is_privatecompany_auto_product(product: str) -> bool:
    return product_family(product) == "privatecompany_auto"


def is_home_plan(product: str, coverage: str = "") -> bool:
    for text in (product, coverage):
        key = normalize_product_key(text)
        if not key:
            continue
        if product_family(text) == "privatecompany_home":
            return True
        if "home electronics" in key or "home warranty" in key or "homebot" in key:
            return True
        if "privatecompany home" in key or key.startswith("home ") or " home " in f" {key} ":
            return True
    return False


def is_consumer_electronics_plan(product: str, coverage: str = "") -> bool:
    """Consumer Electronics M2M — valid plan; not judged against VSC/loan rules."""
    for text in (product, coverage):
        if "consumer electronics" in normalize_product_key(text):
            return True
    return False


def is_autoplan_5_plan(product: str, coverage: str = "") -> bool:
    """Autoplan 5 (M2M or metal) — valid plan; not judged against VSC/loan rules."""
    for text in (product, coverage):
        if "autoplan 5" in normalize_product_key(text):
            return True
    return False


def is_separate_program_plan(product: str, coverage: str = "") -> bool:
    """Plans exempt from generic loan-vs-product Wrong Coverage rules."""
    return (
        is_addon1(product, coverage)
        or is_home_plan(product, coverage)
        or is_consumer_electronics_plan(product, coverage)
        or is_autoplan_5_plan(product, coverage)
    )


_AUTO_PRODUCT_FAMILIES = frozenset({"privatecompany2_vsc", "privatecompany_auto", "privatecompany_vsc_m2m", "privatecompany_vsc_metal"})


def is_auto_plan(product: str, coverage: str = "") -> bool:
    """Vehicle VSC plans that should carry a VIN — not Home, Addon1, CE, or Autoplan 5."""
    if is_separate_program_plan(product, coverage):
        return False
    fam = product_family(product)
    if fam in _AUTO_PRODUCT_FAMILIES:
        return True
    key = normalize_product_key(product)
    if not key:
        return False
    if "yearly" in key and "vsc" in key:
        return True
    if key.startswith("privatecompany vsc") or "privatecompany vsc" in key:
        return True
    if "privatecompany2" in key and "vsc" in key:
        return True
    return False


def is_privatecompany2_vsc_product(product: str) -> bool:
    return product_family(product) == "privatecompany2_vsc"


def is_privatecompany2_term_coverage(coverage: str) -> bool:
    return bool(_PRIVATECOMPANY2_TERM_COVERAGE_RE.search(normalize_text(coverage)))


def is_privatecompany2_vsc_sale(product: str, coverage: str = "") -> bool:
    return is_privatecompany2_vsc_product(product) and is_privatecompany2_term_coverage(coverage)


def is_product_wrong_coverage_exempt(
    *,
    product_check: str,
    product: str = "",
    coverage: str = "",
    loan_id: str = "",
) -> bool:
    """Suppress legacy Wrong Coverage Product Check rows — only VIN + PrivateCompany VSC M2M counts now."""
    check = normalize_text(product_check).lower()
    if not check:
        return False
    if "wrong coverage" in check:
        return True
    if "should not have a loan" in check or "privatecompany3 loan" in check:
        return True
    if "36/48 month" in check:
        return True
    return False


def product_check_is_agent_issue(
    *,
    product_check: str,
    product: str = "",
    coverage: str = "",
    loan_id: str = "",
) -> bool:
    """True when Product Check should count toward agent Prod Wrong stats."""
    check = normalize_text(product_check)
    if not check:
        return False
    low = check.lower()
    # v1.8.242 - Autoplan 5 over 275,000 miles / 25 model years counts; the
    # 'not PrivateCompany2 VSC eligible; coverage plan correct' note never does.
    if FINDING_CRITICAL_INELIGIBLE.lower() in low:
        return True
    if ELIGIBILITY_NOTE_MARKER.lower() in low:
        return False
    if PRODUCT_FINDING_VIN_M2M.lower() in low or "m2m plan not allowed" in low:
        return is_privatecompany_vsc_m2m_product(product) or "privatecompany vsc m2m" in low
    return False


def product_check_is_eligibility_note(text: str) -> bool:
    """True for the v1.8.242 'not PrivateCompany2 VSC eligible; coverage plan correct' note."""
    return ELIGIBILITY_NOTE_MARKER.lower() in str(text or "").lower()


def product_check_is_critical_ineligible(text: str) -> bool:
    """True for the v1.8.242 Autoplan 5 over-limit finding."""
    return FINDING_CRITICAL_INELIGIBLE.lower() in str(text or "").lower()


def allowed_families(finance_group: str) -> set[str]:
    if finance_group == FINANCE_PRIVATECOMPANY2:
        return {"privatecompany2_vsc"}
    if finance_group == FINANCE_PRIVATECOMPANY3:
        return {"privatecompany_auto", "privatecompany_vsc_metal"}
    if finance_group == FINANCE_EB:
        return {"privatecompany_vsc_m2m", "privatecompany_vsc_metal"}
    return set()


def expected_products_label(finance_group: str) -> str:
    if finance_group == FINANCE_PRIVATECOMPANY2:
        return "PrivateCompany2 VSC"
    if finance_group == FINANCE_PRIVATECOMPANY3:
        return "PrivateCompany Auto or PrivateCompany VSC"
    if finance_group == FINANCE_EB:
        return "PrivateCompany VSC M2M, PrivateCompany VSC or Addon1"
    return ""


READ_COVERAGE_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const el = document.getElementById(arguments[0]);
if (!el) return '';
return norm(el.value || el.getAttribute('title') || el.innerText || el.textContent);
"""


def read_product_live(driver) -> str:
    result = driver.execute_script(READ_PRODUCT_JS, list(PRODUCT_INPUT_IDS)) or {}
    return normalize_text(result.get("product"))


def read_coverage_live(driver) -> str:
    raw = driver.execute_script(READ_COVERAGE_JS, COVERAGE_INPUT_ID) or ""
    return normalize_text(raw)


def read_loan_id_live(driver) -> tuple[str, str]:
    """Open Financing tab and read account + company code fields."""
    from payment_core import _read_loan_id_fields, open_policy_tab

    open_policy_tab(
        driver,
        "Financing",
        ready_css=f"#{LOAN_ID_ACCOUNT_INPUT_ID}",
    )
    account, code = _read_loan_id_fields(driver)
    loan_id = normalize_text(account) or normalize_text(code)
    return loan_id, code


def loan_id_from_record(record: dict[str, Any]) -> str:
    for key in (
        "FinanceAccountNumber",
        "finance_account_number",
        "loan_id",
        "LoanID",
    ):
        val = normalize_text(record.get(key))
        if val:
            return val
    return ""


def _verdict_base(
    *,
    loan_id_live: str,
    export_loan_id: str,
    digits: str,
    finance_group: str,
    finance_ok: str,
    product_live: str,
    expected_label: str,
) -> dict[str, str]:
    return {
        "LoanID_Live": loan_id_live,
        "LoanID_Export": export_loan_id,
        "LoanID_Digits": digits,
        "FinanceCompany": finance_group,
        "FinanceCompany_Result": finance_ok,
        "Product_Live": product_live,
        "Product_Expected": expected_label,
    }


def evaluate_product_match(
    *,
    loan_id_live: str,
    product_live: str,
    coverage_live: str = "",
    export_loan_id: str = "",
) -> dict[str, str]:
    """Loan/product finance metadata only — Prod Wrong is VIN + PrivateCompany VSC M2M via apply_vin_m2m_product_rule."""
    loan_id = loan_id_live or export_loan_id
    digits = loan_digits(loan_id)
    finance_group, _ = classify_finance_company(loan_id)
    expected_label = expected_products_label(finance_group)
    product_live = normalize_text(product_live)

    if finance_group == FINANCE_UNCLASSIFIED:
        return {
            **_verdict_base(
                loan_id_live=loan_id_live,
                export_loan_id=export_loan_id,
                digits=digits,
                finance_group=finance_group,
                finance_ok="N/A",
                product_live=product_live,
                expected_label="",
            ),
            "Product_Result": "N/A",
            "Product_Finding": "",
            "Product_Detail": f"non-standard loan digit count ({len(digits)})",
        }

    return {
        **_verdict_base(
            loan_id_live=loan_id_live,
            export_loan_id=export_loan_id,
            digits=digits,
            finance_group=finance_group,
            finance_ok="OK",
            product_live=product_live,
            expected_label=expected_label,
        ),
        "Product_Result": "OK",
        "Product_Finding": "",
        "Product_Detail": "",
    }


def run_ck_a_product_check(
    driver,
    record: dict[str, str],
    *,
    coverage_live: str | None = None,
    product_live: str | None = None,
    loan_id_live: str | None = None,
    vin_live: str | None = None,
    log_fn=None,
) -> dict[str, str]:
    _log = log_fn or (lambda _msg: None)
    from payment_core import open_policy_tab

    if coverage_live is None or product_live is None:
        open_policy_tab(driver, "Details")
        if coverage_live is None:
            coverage_live = read_coverage_live(driver)
        if product_live is None:
            product_live = read_product_live(driver)
    coverage_live = str(coverage_live or "").strip()
    product_live = str(product_live or "").strip()
    _log(f"CK-A coverage on Details: {coverage_live!r}")
    _log(f"CK-A-05 product on Details: {product_live!r}")
    export_loan = loan_id_from_record(record)
    if loan_id_live is None:
        loan_id_live, _code = read_loan_id_live(driver)
    else:
        loan_id_live = str(loan_id_live or "").strip()
    _log(f"CK-A-04 loan on Financing: live={loan_id_live!r} export={export_loan!r}")

    verdict = evaluate_product_match(
        loan_id_live=loan_id_live,
        product_live=product_live,
        coverage_live=coverage_live,
        export_loan_id=export_loan,
    )
    verdict = apply_vin_m2m_product_rule(
        verdict,
        vin_live=str(vin_live or ""),
        product_live=product_live,
        coverage_live=coverage_live,
    )
    verdict["Coverage_Live"] = coverage_live
    verdict["Product_Live"] = product_live or verdict.get("Product_Live", "")
    _log(
        f"CK-A-04/05 result={verdict.get('Product_Result')} "
        f"finance={verdict.get('FinanceCompany')} finding={verdict.get('Product_Finding')!r}"
    )
    return verdict
