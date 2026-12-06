"""Map master sales log export rows to Clark Kent CK-7 targets (PrivateCompany2 VSC / PrivateCompany Home)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

SalesLogClass = Literal["auto", "home", "skip"]

CANONICAL_AUTO = "PrivateCompany2 VSC PCOA"  # v1.8.235 (was "PrivateCompany2 VSC")
CANONICAL_HOME = "PrivateCompany Home"

# Longest first — match _PRIVATECOMPANY_HOME_ADMIN_TIER_NAMES in payment_core.
_HOME_COVERAGE_TOKENS: tuple[str, ...] = (
    "homeplan 2 plus",
    "homeplan 1 plus",
    "consumer electronics",
    "electronics",
    "homeplan 2",
    "homeplan 1",
    "homeplan 3",
    "homeplan 4",
)

_AUTO_COVERAGE_ROOTS: tuple[str, ...] = (
    "autoplan 2",
    "autoplan 1",
    "autoplan 3",
    "autoplan3",
    "autoplan 4",
    "autoplan",
)


def _norm(text: object) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).lower()


# 2026-11-11 (Owner's PC2 coverage mapping): column J may hold the exact Admin plan label instead of the
# CRM product - "{Plan} PC2 PCOA" (PrivateCompany2 auto), "{Plan} *L3" (old PrivateCompany2 auto), "{Plan} L2*" (PrivateCompany Home).
_ADMIN_LABEL_KINDS: tuple[tuple[str, str], ...] = (
    (r"\bpc2\s*pcoa$", "pc2"),
    (r"\*\s*l3$", "l3"),
    (r"\bl2\s*\*$", "home"),
)


def admin_label_kind(text: object) -> str:
    """'pc2' / 'l3' / 'home' when the text is an Admin plan label (ends in PC2 PCOA / *L3 / L2*), else ''.
    The plain CRM products ('PrivateCompany2 VSC PCOA', 'PrivateCompany2 VSC', 'PrivateCompany Home') are NOT labels."""
    t = _norm(text)
    if not t or t in ("privatecompany2 vsc pcoa", "privatecompany2 vsc", "privatecompany home"):
        return ""
    for pattern, kind in _ADMIN_LABEL_KINDS:
        if re.search(pattern, t):
            return kind
    return ""


def product_for_admin_label(text: object) -> str:
    """The CRM product an Admin plan label belongs to ('' when the text is not a label)."""
    return {"pc2": CANONICAL_AUTO, "l3": "PrivateCompany2 VSC", "home": CANONICAL_HOME}.get(admin_label_kind(text), "")


# 2026-11-12 (Owner): Autoplan 5 is back on for the Admin change (CK-9). Column J holds one of these
# four exact Admin plans - Store 1&2: CC / Plus CCP; Store 3: PC2 PCOA / Plus PC2 PCOA. All are 36 months, $0.
_CRITICAL_ADMIN_LABELS: dict[str, str] = {
    "autoplan 5 cc": "Autoplan 5 CC",
    "autoplan 5 plus ccp": "Autoplan 5 Plus CCP",
    "autoplan 5 pc2 pcoa": "Autoplan 5 PC2 PCOA",
    "autoplan 5 plus pc2 pcoa": "Autoplan 5 Plus PC2 PCOA",
}
# Plus <-> regular counterpart on the same store.
_CRITICAL_PLUS_SWAP: dict[str, str] = {
    "Autoplan 5 CC": "Autoplan 5 Plus CCP",
    "Autoplan 5 PC2 PCOA": "Autoplan 5 Plus PC2 PCOA",
}


def critical_admin_label(text: object) -> str:
    """The exact Admin Autoplan 5 plan when the text is one of the four labels, else ''."""
    return _CRITICAL_ADMIN_LABELS.get(_norm(text), "")


def critical_label_for_coverage(label: object, coverage: object) -> tuple[str, bool]:
    """(label to use, corrected?) - a Plus contract always gets the Plus plan of its store, a regular contract
    the regular one. Guards the old lookup bug (Plus M2M on Store 1&2 mapped to 'Autoplan 5 CC')."""
    exact = critical_admin_label(label)
    if not exact:
        return "", False
    is_plus_label = exact in _CRITICAL_PLUS_SWAP.values()
    is_plus_coverage = "autoplan 5 plus" in _norm(coverage)
    if is_plus_coverage and not is_plus_label:
        return _CRITICAL_PLUS_SWAP[exact], True
    if not is_plus_coverage and is_plus_label and _norm(coverage):
        regular = {v: k for k, v in _CRITICAL_PLUS_SWAP.items()}
        return regular[exact], True
    return exact, False


def _is_autoplan_5(product: str, coverage: str) -> bool:
    if "autoplan 5" in product or product.startswith("privatecompany autoplan 5"):
        return True
    if "autoplan 5" in coverage:
        return True
    if coverage.startswith("critical ") or coverage.endswith(" critical"):
        return True
    return False


def _coverage_suggests_home(coverage: str) -> bool:
    c = _norm(coverage)
    if not c:
        return False
    for token in _HOME_COVERAGE_TOKENS:
        if token in c:
            return True
    return False


def _coverage_suggests_auto(coverage: str) -> bool:
    c = _norm(coverage)
    if not c:
        return False
    for root in _AUTO_COVERAGE_ROOTS:
        if root in c.replace("-", " "):
            return True
    return False


def _product_suggests_home(product: str, plan_type: str) -> bool:
    if "home" in product:
        return True
    if "home" in _norm(plan_type):
        return True
    return False


def _product_suggests_auto(product: str, plan_type: str) -> bool:
    if "vsc" in product or "privatecompany auto" in product:
        return True
    if "privatecompany2" in product and "home" not in product:
        return True
    pt = _norm(plan_type)
    if "vsc" in pt or "vehicle service" in pt:
        return True
    if "m2m vsc" in pt:
        return True
    return False


def classify_sales_log_row(record: dict[str, str]) -> tuple[SalesLogClass, str]:
    """
    Classify a sales-log row for PCA CK-7.

    Returns (class, skip_reason). skip_reason is empty unless class is skip.
    """
    product = _norm(record.get("ProductName"))
    coverage = _norm(record.get("CoverageName"))
    plan_type = _norm(record.get("PlanType"))

    if _is_autoplan_5(product, coverage):
        return "skip", "Autoplan 5 — out of PCA CK-7 scope"

    if product == "privatecompany auto":
        return "skip", "PrivateCompany Auto PrivateCompany3 — not PrivateCompany2 VSC PCA (v1)"

    if _product_suggests_home(product, plan_type):
        return "home", ""

    if _coverage_suggests_home(coverage) and not _product_suggests_auto(product, plan_type):
        return "home", ""

    if _product_suggests_auto(product, plan_type) and _coverage_suggests_auto(coverage):
        return "auto", ""

    if _product_suggests_auto(product, plan_type) and coverage:
        return "auto", ""

    if _coverage_suggests_auto(coverage) and product and "home" not in product:
        return "auto", ""

    if not product and not coverage:
        return "skip", "Missing ProductName and CoverageName"

    return "skip", f"No PCA mapping for product={product!r} coverage={coverage!r}"


def canonical_product_name(classification: SalesLogClass) -> str:
    if classification == "auto":
        return CANONICAL_AUTO
    if classification == "home":
        return CANONICAL_HOME
    return ""


@dataclass(frozen=True)
class SalesLogPCAResult:
    classification: SalesLogClass
    product_resolved: str
    coverage_resolved: str
    skip_reason: str
    ck7_eligible: bool


def apply_sales_log_pca_map(record: dict[str, str]) -> SalesLogPCAResult:
    """
    Resolve CK-7 ProductName from sales-log export values.

    CoverageName is left as exported. Price is never expanded here or in payment_core:
    CK-7 CRM premium = TotalCost (P) + DownPaymentAmount (AP); CK-9 Admin retail = P
    (v1.8.227). FinancePaymentAmount (a monthly) alone is not a price, so it no longer
    makes a row CK-7 eligible.
    """
    raw_product = str(record.get("ProductName") or "").strip()
    raw_coverage = str(record.get("CoverageName") or "").strip()
    label_product = product_for_admin_label(raw_product)
    if label_product and not _is_autoplan_5(_norm(raw_product), _norm(raw_coverage)):
        # 2026-11-11: J is an Admin plan label -> its CRM product decides auto/home (never the label text).
        classification, skip_reason = ("home" if label_product == CANONICAL_HOME else "auto"), ""
        resolved_product = label_product
    else:
        classification, skip_reason = classify_sales_log_row(record)
        resolved_product = canonical_product_name(classification)
    total = str(record.get("TotalCost") or "").strip()

    # PCA CRM CK-7: auto → PrivateCompany2 VSC PCOA, home → always PrivateCompany Home (36-month tier + OptionList).
    ck7_eligible = (
        classification in ("auto", "home")
        and bool(resolved_product)
        and bool(raw_coverage)
        and bool(total)
    )

    return SalesLogPCAResult(
        classification=classification,
        product_resolved=resolved_product,
        coverage_resolved=raw_coverage,
        skip_reason=skip_reason,
        ck7_eligible=ck7_eligible,
    )


def should_auto_apply_sales_log_pca(record: dict[str, str]) -> bool:
    """Fail-safe: map export ProductName when BH omitted but row looks like sales log."""
    raw_flag = _norm(record.get("run_sales_log_pca") or record.get("Run_SalesLogPCA"))
    if raw_flag in ("y", "yes", "true", "1"):
        return True
    product = _norm(record.get("ProductName"))
    if product in ("privatecompany2 vsc", "privatecompany2 vsc pcoa", "privatecompany home"):
        return False
    if "privatecompany" in product and (
        "m2m" in product or "vsc" in product or "home" in product
    ):
        return True
    return False


def pca_row_is_home(record: dict[str, str]) -> bool:
    """True when a PCA row is an PrivateCompany Home product (CRM CK-7 uses the PrivateCompany Home grid)."""
    cls = str(record.get("SalesLogPCA_Class") or "").strip().lower()
    if cls == "home":
        return True
    kind = admin_label_kind(record.get("ProductName_AdminLabel") or record.get("ProductName"))
    if kind:                                  # 2026-11-11: J holds an Admin label - its suffix decides
        return kind == "home"
    product = _norm(record.get("ProductName"))
    raw = _norm(record.get("ProductName_Raw") or record.get("ProductName"))
    if product == _norm(CANONICAL_HOME) or "home" in product and "vsc" not in product:
        return True
    if "privatecompany home" in raw or (
        "home" in raw and "m2m" in raw and "vsc" not in raw
    ):
        return True
    plan = _norm(record.get("PlanType"))
    if _product_suggests_home(raw or product, plan) and not _product_suggests_auto(
        raw or product, plan
    ):
        if _coverage_suggests_home(_norm(record.get("CoverageName") or "")):
            return True
    return False


def apply_sales_log_pca_to_record(record: dict[str, str]) -> SalesLogPCAResult:
    """Mutate record in place with resolved CK-7 fields and audit keys.

    2026-11-11: a row whose column J was an Admin plan label (ProductName_AdminLabel set by the loader) keeps its
    J product exactly - it is never overwritten with the canonical product (an old '*L3' label must stay on
    'PrivateCompany2 VSC', not become 'PrivateCompany2 VSC PCOA')."""
    admin_label = str(record.get("ProductName_AdminLabel") or "").strip() or (
        str(record.get("ProductName") or "").strip() if admin_label_kind(record.get("ProductName")) else ""
    )
    result = apply_sales_log_pca_map(record)
    record["ProductName_Raw"] = admin_label or str(record.get("ProductName") or "").strip()
    record["CoverageName_Raw"] = str(record.get("CoverageName") or "").strip()
    record["SalesLogPCA_Class"] = result.classification
    record["SalesLogPCA_SkipReason"] = result.skip_reason
    record["ProductName_Resolved"] = result.product_resolved
    record["CoverageName_Resolved"] = result.coverage_resolved
    if result.product_resolved and not admin_label:
        record["ProductName"] = result.product_resolved
    return result
