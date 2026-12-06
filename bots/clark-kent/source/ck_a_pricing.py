"""CK-A — live Finance Payment + Total Cost review thresholds (Invalid Price)."""
from __future__ import annotations

from decimal import Decimal

from ck_a_payments import format_money, parse_money

FINANCE_PAYMENT_INPUT_ID = (
    "ctl00_ContentPlaceHolder1_DetailsFormView_rntFinFinancePayment"
)

# Review thresholds are private values (cap limited prices); production reads them from private config.
# 0 in this public copy fails closed: every policy is flagged for a person to review.
FINANCE_PAYMENT_REVIEW_MAX = Decimal("0")
FINANCE_PAYMENT_THOUSANDS_MIN = Decimal("0")
TOTAL_COST_REVIEW_MAX = Decimal("0")


def evaluate_pricing_review(
    finance_payment_live: str,
    total_cost_live: str,
) -> dict[str, str]:
    """Flag live Details finance payment / total cost when over review thresholds."""
    fp = parse_money(finance_payment_live)
    tc = parse_money(total_cost_live)
    fp_display = (
        format_money(fp)
        if fp is not None
        else str(finance_payment_live or "").strip()
    )
    tc_display = (
        format_money(tc)
        if tc is not None
        else str(total_cost_live or "").strip()
    )

    findings: list[str] = []
    if fp is not None:
        if fp >= FINANCE_PAYMENT_THOUSANDS_MIN:
            findings.append(
                f"Finance payment {fp_display} is in the thousands — likely wrong monthly amount"
            )
        elif fp > FINANCE_PAYMENT_REVIEW_MAX:
            findings.append(
                f"Finance payment {fp_display} exceeds "
                f"${FINANCE_PAYMENT_REVIEW_MAX.quantize(Decimal('1'))} review threshold"
            )

    if tc is not None and tc > TOTAL_COST_REVIEW_MAX:
        findings.append(
            f"Total cost {tc_display} exceeds "
            f"${TOTAL_COST_REVIEW_MAX.quantize(Decimal('1')):,} review threshold"
        )

    if findings:
        text = "; ".join(dict.fromkeys(findings))
        return {
            "FinancePayment_Live": fp_display,
            "Pricing_Result": "Incorrect",
            "Pricing_Finding": text,
            "Pricing_Check": text,
        }

    if fp is None and tc is None:
        result = "Unknown"
    else:
        result = "OK"

    return {
        "FinancePayment_Live": fp_display,
        "Pricing_Result": result,
        "Pricing_Finding": "",
        "Pricing_Check": "",
    }
