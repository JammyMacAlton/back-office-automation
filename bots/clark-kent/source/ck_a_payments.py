"""CK-A — fast read-only Payments grid scrape (Down Payments only) + Total Cost reconcile."""
from __future__ import annotations

import logging
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable

from ck_a_product import normalize_product_key, product_family

logger = logging.getLogger(__name__)

PAYMENTS_GRID_DATA_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rgPayments_GridData"
PAYMENTS_MASTER_TABLE_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rgPayments_ctl00"
TOTAL_COST_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rntTotalCost"
DOWN_PMT_AMOUNT_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_rntDownPmtAmount"
FINANCE_PAYMENT_INPUT_ID = (
    "ctl00_ContentPlaceHolder1_DetailsFormView_rntFinFinancePayment"
)

FINDING_MONTHLY_MISMATCH = "Monthly cost does not match Total Cost"
FINDING_TOTAL_MISMATCH = "Total cost does not match monthly x 48 + down payment"
FINDING_DOWN_PMT_MISMATCH = "Down payment does not match Down Pmt Amount"
PRIVATECOMPANY2_TERM_MONTHS = 48
PRIVATECOMPANY2_TOTAL_TOLERANCE = Decimal("0.10")

READ_DETAILS_COST_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
function val(id) {
  const el = document.getElementById(id);
  if (!el) return '';
  return norm(el.value || el.getAttribute('value') || el.innerText || el.textContent);
}
return {
  total_cost: val(arguments[0]),
  down_pmt_amount: val(arguments[1]),
  product: val(arguments[2]),
  coverage: val(arguments[3]),
  finance_payment: val(arguments[4]),
};
"""

READ_TOTAL_COST_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const el = document.getElementById(arguments[0]);
if (!el) return '';
return norm(el.value || el.getAttribute('value') || el.innerText || el.textContent);
"""

SCRAPE_PAYMENTS_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const tableId = arguments[0];
const gridId = arguments[1];
const table = document.getElementById(tableId)
  || document.querySelector('table[id*="rgPayments"][id*="_ctl00"].rgMasterTable')
  || (document.getElementById(gridId)
      ? document.getElementById(gridId).querySelector('table.rgMasterTable')
      : null);
if (!table) {
  return { ok: false, error: 'Payments rgMasterTable not found', rows: [] };
}
const rows = [];
for (const row of table.querySelectorAll('tbody tr.rgRow, tbody tr.rgAltRow')) {
  if (row.querySelector('th') || (row.className || '').includes('rgFilter')) continue;
  const cells = [...row.cells];
  if (cells.length < 10) continue;
  rows.push({
    date: norm(cells[5].innerText || cells[5].textContent),
    type: norm(cells[6].innerText || cells[6].textContent),
    amount: norm(cells[7].innerText || cells[7].textContent),
    status: norm(cells[8].innerText || cells[8].textContent),
    method: norm(cells[9].innerText || cells[9].textContent),
  });
}
return { ok: true, rows, tableId: table.id || '' };
"""


def parse_money(raw: str) -> Decimal | None:
    text = str(raw or "").strip()
    if not text:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", text.replace(",", ""))
    if not cleaned or cleaned in (".", "-", "-."):
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def format_money(value: Decimal | None) -> str:
    if value is None:
        return ""
    quantized = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"${quantized:,}"


def money_equal(left: str, right: str, *, tolerance: Decimal = Decimal("0.02")) -> bool:
    a = parse_money(left)
    b = parse_money(right)
    if a is None or b is None:
        return False
    return abs(a - b) <= tolerance


def is_privatecompany2_term_product(product: str) -> bool:
    """PrivateCompany2 VSC uses monthly x 48 + down = Total Cost (monthly derived from Total - Down)."""
    family = product_family(product)
    if family == "privatecompany2_vsc":
        return True
    key = normalize_product_key(product)
    return "privatecompany2" in key and "vsc" in key and "m2m" not in key


def read_total_cost_live(driver) -> str:
    raw = driver.execute_script(READ_TOTAL_COST_JS, TOTAL_COST_INPUT_ID) or ""
    amount = parse_money(str(raw))
    return format_money(amount) if amount is not None else str(raw or "").strip()


def read_details_cost_bundle(driver) -> dict[str, str]:
    """One JS call: Total Cost, Down Pmt, Finance Payment, Product, Coverage."""
    data = driver.execute_script(
        READ_DETAILS_COST_JS,
        TOTAL_COST_INPUT_ID,
        DOWN_PMT_AMOUNT_INPUT_ID,
        "ctl00_ContentPlaceHolder1_DetailsFormView_txtProduct",
        "ctl00_ContentPlaceHolder1_DetailsFormView_txtCoverage",
        FINANCE_PAYMENT_INPUT_ID,
    ) or {}
    total = parse_money(str(data.get("total_cost") or ""))
    down = parse_money(str(data.get("down_pmt_amount") or ""))
    finance = parse_money(str(data.get("finance_payment") or ""))
    return {
        "TotalCost_Live": format_money(total) if total is not None else str(data.get("total_cost") or "").strip(),
        "DownPmtAmount_Live": format_money(down) if down is not None else str(data.get("down_pmt_amount") or "").strip(),
        "FinancePayment_Live": (
            format_money(finance)
            if finance is not None
            else str(data.get("finance_payment") or "").strip()
        ),
        "Product_Live": str(data.get("product") or "").strip(),
        "Coverage_Live": str(data.get("coverage") or "").strip(),
    }


def evaluate_payment_rows(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Sum Processed Down Payment rows only (charged + waived). No monthly-row scan."""
    waived = Decimal("0")
    charged = Decimal("0")
    saw_waived = False
    saw_charged = False

    for row in rows:
        ptype = str(row.get("type") or "").strip().casefold()
        status = str(row.get("status") or "").strip().casefold()
        method = str(row.get("method") or "").strip().casefold()
        if ptype != "down payment" or status != "processed":
            continue
        amount = parse_money(str(row.get("amount") or ""))
        if amount is None:
            continue
        if method == "waived down payment":
            waived += amount
            saw_waived = True
        else:
            charged += amount
            saw_charged = True

    dp_sum = None
    if saw_waived or saw_charged:
        dp_sum = waived + charged

    return {
        "WaivedDownPayment": format_money(waived) if saw_waived else "",
        "DownPayment_Charged": format_money(charged) if saw_charged else "",
        "DownPayment_Sum": format_money(dp_sum) if dp_sum is not None else "",
        "MonthlyCost_FromPayments": format_money(dp_sum) if dp_sum is not None else "",
        "MonthlyCost": format_money(dp_sum) if dp_sum is not None else "",
    }


def reconcile_m2m_total(
    payment_totals: dict[str, str],
    total_cost_live: str,
) -> dict[str, str]:
    """M2M: charged DP + waived DP should equal Details Total Cost."""
    perceived = str(
        payment_totals.get("DownPayment_Sum")
        or payment_totals.get("MonthlyCost_FromPayments")
        or payment_totals.get("MonthlyCost")
        or ""
    ).strip()
    total = format_money(parse_money(total_cost_live)) if parse_money(total_cost_live) else str(
        total_cost_live or ""
    ).strip()

    out = dict(payment_totals)
    out["CostMode"] = "m2m_dp_sum"
    out["TotalCost_Live"] = total
    out["MonthlyCost_FromPayments"] = perceived
    out["MonthlyCost_Wrong"] = ""
    out["MonthlyCost_Correct"] = ""
    out["MonthlyCost_Result"] = "Unknown"
    out["MonthlyCost_Finding"] = ""
    out["ExpectedTotal_FromFormula"] = ""

    if not perceived and not total:
        out["MonthlyCost"] = ""
        return out
    if not perceived or not total:
        out["MonthlyCost"] = perceived or total
        return out

    if money_equal(perceived, total):
        out["MonthlyCost"] = perceived
        out["MonthlyCost_Result"] = "OK"
        return out

    out["MonthlyCost"] = perceived
    out["MonthlyCost_Result"] = "Incorrect"
    out["MonthlyCost_Finding"] = FINDING_MONTHLY_MISMATCH
    out["MonthlyCost_Wrong"] = perceived
    out["MonthlyCost_Correct"] = total
    return out


def reconcile_privatecompany2_term_total(
    payment_totals: dict[str, str],
    *,
    total_cost_live: str,
    down_pmt_amount_live: str,
    term_months: int = PRIVATECOMPANY2_TERM_MONTHS,
) -> dict[str, str]:
    """PrivateCompany2 VSC — Down Payments only on the grid.

    1) Return waived / charged / DP sum
    2) DP sum should equal Details rntDownPmtAmount
    3) Monthly price = (TotalCost - DownPmtAmount) / 48
    4) monthly x 48 + DownPmtAmount should equal Total Cost
    """
    dp_sum = str(
        payment_totals.get("DownPayment_Sum")
        or payment_totals.get("MonthlyCost_FromPayments")
        or ""
    ).strip()
    total = format_money(parse_money(total_cost_live)) if parse_money(total_cost_live) else str(
        total_cost_live or ""
    ).strip()
    down = format_money(parse_money(down_pmt_amount_live)) if parse_money(
        down_pmt_amount_live
    ) else str(down_pmt_amount_live or "").strip()

    out = dict(payment_totals)
    out.pop("MonthlyPayment_FromPayments", None)
    out["CostMode"] = "privatecompany2_term_48"
    out["TotalCost_Live"] = total
    out["DownPmtAmount_Live"] = down
    out["MonthlyCost_Wrong"] = ""
    out["MonthlyCost_Correct"] = ""
    out["MonthlyCost_Result"] = "Unknown"
    out["MonthlyCost_Finding"] = ""
    out["ExpectedTotal_FromFormula"] = ""
    out["MonthlyCost"] = ""

    total_amt = parse_money(total)
    down_amt = parse_money(down)
    findings: list[str] = []

    if dp_sum and down and not money_equal(dp_sum, down):
        findings.append(FINDING_DOWN_PMT_MISMATCH)

    if total_amt is None or down_amt is None:
        if findings:
            out["MonthlyCost_Result"] = "Incorrect"
            out["MonthlyCost_Finding"] = "; ".join(dict.fromkeys(findings))
        return out

    monthly_amt = ((total_amt - down_amt) / Decimal(term_months)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    out["MonthlyCost"] = format_money(monthly_amt)

    expected = (monthly_amt * Decimal(term_months) + down_amt).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    out["ExpectedTotal_FromFormula"] = format_money(expected)

    if not money_equal(format_money(expected), total, tolerance=PRIVATECOMPANY2_TOTAL_TOLERANCE):
        findings.append(FINDING_TOTAL_MISMATCH)
        out["MonthlyCost_Wrong"] = format_money(expected)
        out["MonthlyCost_Correct"] = total

    if findings:
        out["MonthlyCost_Result"] = "Incorrect"
        out["MonthlyCost_Finding"] = "; ".join(dict.fromkeys(findings))
        return out

    out["MonthlyCost_Result"] = "OK"
    out["MonthlyCost_Finding"] = ""
    return out


def reconcile_cost_for_product(
    payment_totals: dict[str, str],
    *,
    product_live: str,
    total_cost_live: str,
    down_pmt_amount_live: str = "",
) -> dict[str, str]:
    if is_privatecompany2_term_product(product_live):
        return reconcile_privatecompany2_term_total(
            payment_totals,
            total_cost_live=total_cost_live,
            down_pmt_amount_live=down_pmt_amount_live,
        )
    return reconcile_m2m_total(payment_totals, total_cost_live)


def scrape_down_payment_totals(
    driver,
    *,
    total_cost_live: str = "",
    down_pmt_amount_live: str = "",
    product_live: str = "",
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """Open Payments tab (read-only); scrape Down Payment rows only; reconcile by product."""
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    from payment_core import open_policy_tab

    driver.switch_to.default_content()
    if not total_cost_live or not product_live:
        try:
            open_policy_tab(driver, "Details")
            bundle = read_details_cost_bundle(driver)
            total_cost_live = total_cost_live or bundle.get("TotalCost_Live", "")
            down_pmt_amount_live = down_pmt_amount_live or bundle.get("DownPmtAmount_Live", "")
            product_live = product_live or bundle.get("Product_Live", "")
        except Exception:
            pass

    _log(
        f"CK-A cost context product={product_live!r} "
        f"total={total_cost_live!r} down_pmt={down_pmt_amount_live!r}"
    )
    _log("CK-A payments — opening Payments tab (Down Payment rows only)")
    open_policy_tab(
        driver,
        "Payments",
        ready_css=f"#{PAYMENTS_GRID_DATA_ID}",
    )
    raw = driver.execute_script(
        SCRAPE_PAYMENTS_JS,
        PAYMENTS_MASTER_TABLE_ID,
        PAYMENTS_GRID_DATA_ID,
    ) or {}
    rows = list(raw.get("rows") or []) if raw.get("ok") else []
    if not raw.get("ok"):
        _log(f"CK-A payments scrape miss: {raw.get('error') or 'unknown'}")
    totals = reconcile_cost_for_product(
        evaluate_payment_rows(rows),
        product_live=product_live,
        total_cost_live=total_cost_live,
        down_pmt_amount_live=down_pmt_amount_live,
    )
    _log(
        f"CK-A payments rows={len(rows)} mode={totals.get('CostMode')} "
        f"waived={totals.get('WaivedDownPayment')!r} "
        f"down={totals.get('DownPayment_Charged')!r} "
        f"dp_sum={totals.get('DownPayment_Sum') or totals.get('MonthlyCost_FromPayments')!r} "
        f"monthly={totals.get('MonthlyCost')!r} "
        f"formula={totals.get('ExpectedTotal_FromFormula')!r} "
        f"total={totals.get('TotalCost_Live')!r} "
        f"match={totals.get('MonthlyCost_Result')!r}"
    )
    return totals
