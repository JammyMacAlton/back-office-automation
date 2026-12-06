"""CK-A — read-only PrivateCompany2 VSC Finance Months check (Financing tab)."""
from __future__ import annotations

import logging
from typing import Any, Callable

from ck_a_product import is_privatecompany2_vsc_product
from payment_core import (
    _PRIVATECOMPANY2_CK9_PLAN_FAMILIES_DEFAULT_36,
    _PRIVATECOMPANY2_CK9_PLAN_FAMILIES_DEFAULT_48,
    _admin_privatecompany2_plan_family,
    _admin_normalize_ck9_term,
    _coverage_plan_month,
    _read_finance_months_text,
)

logger = logging.getLogger(__name__)

FINDING_PREFIX = "Finance months incorrect"
FINDING_MISSING = f"{FINDING_PREFIX} — finance months missing on Financing tab"
FINDING_INVALID = f"{FINDING_PREFIX} — must be 36 or 48 for PrivateCompany2 VSC"
FINDING_NO_48_STANDARD = (
    f"{FINDING_PREFIX} — Autoplan 1 has no 48-month plan"
)


def _normalize_months(raw: str) -> str:
    return _admin_normalize_ck9_term(str(raw or "").strip())


def _resolve_expected_privatecompany2_months(
    coverage_live: str,
    term_export: str = "",
) -> str:
    """Expected finance months from coverage, export Term, or plan-family default."""
    name_month = _normalize_months(_coverage_plan_month(coverage_live) or "")
    col_month = _normalize_months(term_export)
    family = _admin_privatecompany2_plan_family(coverage_live)

    if name_month in ("36", "48"):
        return name_month
    if col_month in ("36", "48"):
        return col_month
    if family in _PRIVATECOMPANY2_CK9_PLAN_FAMILIES_DEFAULT_48:
        return "48"
    if family in _PRIVATECOMPANY2_CK9_PLAN_FAMILIES_DEFAULT_36:
        return "36"
    return ""


def evaluate_privatecompany2_finance_months(
    product_live: str,
    coverage_live: str,
    finance_months_live: str,
    *,
    term_export: str = "",
) -> dict[str, str]:
    """Flag PrivateCompany2 VSC when live Finance Months is missing, invalid, or deviates."""
    live = _normalize_months(finance_months_live)
    live_display = str(finance_months_live or "").strip()

    base: dict[str, str] = {
        "FinanceMonths_Live": live_display,
        "FinanceMonths_Expected": "",
        "Term_Result": "OK",
        "Term_Finding": "",
        "Term_Check": "",
    }

    if not is_privatecompany2_vsc_product(product_live):
        return base

    expected = _resolve_expected_privatecompany2_months(coverage_live, term_export)
    base["FinanceMonths_Expected"] = expected

    if not live:
        finding = FINDING_MISSING
        base.update(
            {
                "Term_Result": "Incorrect",
                "Term_Finding": finding,
                "Term_Check": finding,
            }
        )
        return base

    if live not in ("36", "48"):
        finding = f"{FINDING_INVALID} (live: {live_display or live})"
        base.update(
            {
                "Term_Result": "Incorrect",
                "Term_Finding": finding,
                "Term_Check": finding,
            }
        )
        return base

    family = _admin_privatecompany2_plan_family(coverage_live)
    if family == "autoplan_1" and live == "48":
        base.update(
            {
                "Term_Result": "Incorrect",
                "Term_Finding": FINDING_NO_48_STANDARD,
                "Term_Check": FINDING_NO_48_STANDARD,
            }
        )
        return base

    if expected and live != expected:
        finding = (
            f"{FINDING_PREFIX} — expected {expected}, live {live_display or live}"
        )
        base.update(
            {
                "Term_Result": "Incorrect",
                "Term_Finding": finding,
                "Term_Check": finding,
            }
        )
        return base

    return base


def run_ck_a_term_check(
    driver,
    *,
    product_live: str,
    coverage_live: str,
    term_export: str = "",
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Read live Finance Months on Financing tab and evaluate for PrivateCompany2 VSC."""
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    live_raw = _read_finance_months_text(driver)
    _log(
        f"CK-A term check product={product_live!r} coverage={coverage_live!r} "
        f"live_months={live_raw!r} export_term={term_export!r}"
    )
    verdict = evaluate_privatecompany2_finance_months(
        product_live,
        coverage_live,
        live_raw,
        term_export=term_export,
    )
    _log(
        f"CK-A term check result={verdict.get('Term_Result')} "
        f"expected={verdict.get('FinanceMonths_Expected')!r} "
        f"finding={verdict.get('Term_Finding')!r}"
    )
    return verdict
