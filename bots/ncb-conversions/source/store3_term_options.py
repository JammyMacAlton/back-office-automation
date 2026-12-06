"""Store 3 Auto special-terms dropdown (PC2 PCOA + month/mileage labels). QoL-N32, QoL-N33."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from selenium.webdriver.support.ui import Select

_DATA_PATH = Path(__file__).resolve().parent / "data" / "store3_pc2_pcoa_terms.json"
STORE3_DEALER_SLUG = "<dealer-store-3>"

TERM_VISIBLE_LABELS = {
    "36": "36 Month/250,000",
    "48": "48 Month/250,000",
    "60": "60 Month/250,000",
}


@dataclass(frozen=True)
class AutoTermSelectResult:
    picked: str | None
    warning: str | None
    option_texts: tuple[str, ...]


def load_store3_pc2_pcoa_data() -> dict:
    with _DATA_PATH.open(encoding="utf-8") as f:
        return json.load(f)


def pc2_pcoa_months_by_label() -> dict[str, int]:
    data = load_store3_pc2_pcoa_data()
    return {t["name"]: int(t["months"]) for t in data.get("terms", [])}


def parse_privatecompany2_term_months(text: str | None) -> int | None:
    """Parse term months from quote UI or dealer loans-list term column (Store 2 + 3).

    Store 3 often shows plan labels (e.g. ``Autoplan 3 PC2 PCOA``) instead of ``48 Month/250,000``.
    Must not treat the ``5`` in ``PC2`` as the term length.
    """
    s = str(text or "").strip()
    if not s:
        return None

    month_match = re.search(r"(\d+)\s*month", s, re.I)
    if month_match:
        try:
            return int(month_match.group(1))
        except ValueError:
            pass

    by_label = pc2_pcoa_months_by_label()
    if s in by_label:
        return by_label[s]
    lower = s.lower()
    for name, months in by_label.items():
        if name.lower() == lower:
            return months
    for name, months in sorted(by_label.items(), key=lambda item: len(item[0]), reverse=True):
        if name.lower() in lower:
            return months

    if re.search(r"pc2\s*pcoa|\beba\b", lower):
        return None

    for token in ("36", "48", "60"):
        if re.search(rf"\b{token}\b", s):
            return int(token)

    two_digit = re.search(r"\b(\d{2})\b", s)
    if two_digit:
        value = int(two_digit.group(1))
        if value in (35, 36, 48, 60):
            return value

    legacy = re.search(r"\d+", s)
    if legacy:
        try:
            value = int(legacy.group())
            if value in (35, 36, 48, 60):
                return value
        except ValueError:
            pass
    return None


def store3_auto_list_term_matches(
    csv_term: int | None,
    page_term: int | None,
    *,
    term_raw: str = "",
) -> bool:
    """Store 3 loans-list term column vs CSV Term (headed audit 2026-09-24).

    Live list shows financed months like ``35 mo`` / ``48 mo``, not PC2 PCOA quote labels.
    CSV Term is often warranty/special-terms months (e.g. 48) while the list shows 35 mo.
    """
    if csv_term is None or page_term is None:
        return False
    if csv_term == page_term:
        return True
    raw = str(term_raw or "").strip().lower()
    if page_term == 35 and csv_term in (36, 48, 60):
        return True
    if page_term == 36 and csv_term in (48, 60):
        return True
    if page_term == 48 and csv_term in (48, 60):
        return True
    if "35 mo" in raw and csv_term in (36, 48, 60):
        return True
    return False


def protection_to_pc2_pcoa_label() -> dict[str, str]:
    data = load_store3_pc2_pcoa_data()
    return dict(data.get("protection_to_term_label") or {})


def _only_digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def _non_empty_options(options: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for value, text in options:
        t = (text or "").strip()
        if not t:
            continue
        out.append((value or "", t))
    return out


def _select_term_by_months_from_options(
    options: list[tuple[str, str]], months_str: str
) -> str | None:
    """Prefer /250,000 labels; fall back to month substring in option text."""
    months = _only_digits(months_str) or "36"
    if months not in ("36", "48", "60"):
        m = re.search(r"\d+", str(months_str))
        months = m.group(0) if m else "36"

    preferred = TERM_VISIBLE_LABELS.get(months)
    if preferred:
        for _v, text in options:
            if text == preferred or preferred.lower() in text.lower():
                return text
        for _v, text in options:
            if "/250,000" in text and months in text:
                return text
        for _v, text in options:
            if months in text:
                return text

    fallback = TERM_VISIBLE_LABELS.get(months, f"{months} months")
    for _v, text in options:
        if text == fallback or fallback.lower() in text.lower():
            return text
    return None


def _protection_token_score(protection: str, option_text: str) -> int:
    prot = (protection or "").lower()
    opt = (option_text or "").lower()
    if not prot or not opt:
        return 0
    score = 0
    for token in (
        "autoplan 3 upgrade",
        "autoplan 3",
        "autoplan 4 upgrade",
        "autoplan 4",
        "autoplan 2 upgrade",
        "autoplan 2",
        "autoplan 1 upgrade",
        "autoplan 1",
        "autoplan 5",
        "autoplan 6",
    ):
        if token in prot and token.replace(" ", "") in opt.replace(" ", ""):
            score += len(token)
        elif token in prot and token in opt:
            score += len(token)
    if "upgrade" in prot and "upgrade" in opt:
        score += 5
    return score


def pick_auto_special_term_text(
    options: list[tuple[str, str]],
    *,
    protection: str,
    months_key: str,
    prot_map: dict[str, str] | None = None,
) -> AutoTermSelectResult:
    """Pure selection logic (unit-testable). Returns visible text to select."""
    opts = _non_empty_options(options)
    texts = tuple(t for _v, t in opts)
    prot_map = prot_map if prot_map is not None else protection_to_pc2_pcoa_label()

    picked = _select_term_by_months_from_options(opts, months_key)
    if picked:
        return AutoTermSelectResult(picked, None, texts)

    mapped = (prot_map.get((protection or "").strip()) or "").strip()
    if mapped:
        for _v, text in opts:
            if text == mapped or mapped.lower() == text.lower():
                return AutoTermSelectResult(text, None, texts)

    if len(opts) == 1:
        return AutoTermSelectResult(opts[0][1], None, texts)

    if len(opts) > 1:
        scored = sorted(
            (( _protection_token_score(protection, text), text) for _v, text in opts),
            reverse=True,
        )
        if scored and scored[0][0] > 0:
            return AutoTermSelectResult(scored[0][1], None, texts)

    return AutoTermSelectResult(None, None, texts)


def term_month_mismatch_warning(picked_text: str, csv_months: str) -> str | None:
    months = _only_digits(csv_months) or ""
    if not months or not picked_text:
        return None
    by_label = pc2_pcoa_months_by_label()
    if picked_text not in by_label:
        return None
    export_mo = str(by_label[picked_text])
    if export_mo != months:
        return (
            f"PC2 PCOA term {picked_text!r} export months={export_mo} "
            f"≠ CSV Term={months} (verify pricing)"
        )
    return None


def apply_auto_special_term_select(
    term_select_el,
    row: dict,
    *,
    protection_headers: tuple[str, ...],
    row_get_ci: Callable,
    auto_term_months_for_protections: Callable,
    dispatch_change_and_blur: Callable,
    driver,
) -> AutoTermSelectResult:
    """Select special-terms on Auto protections page; raises nothing (caller fails fast)."""
    protection = str(row_get_ci(row, *protection_headers) or "").strip()
    months_key = auto_term_months_for_protections(row.get("Term", "36"))

    sel = Select(term_select_el)
    options = [(o.get_attribute("value") or "", (o.text or "").strip()) for o in sel.options]
    result = pick_auto_special_term_text(
        options, protection=protection, months_key=months_key
    )

    if result.picked:
        for _v, text in _non_empty_options(options):
            if text == result.picked:
                sel.select_by_visible_text(text)
                break
        dispatch_change_and_blur(driver, term_select_el)
        warning = term_month_mismatch_warning(result.picked, str(row.get("Term", "")))
        return AutoTermSelectResult(result.picked, warning, result.option_texts)

    dispatch_change_and_blur(driver, term_select_el)
    return result


def format_term_select_failure(result: AutoTermSelectResult, months_key: str) -> str:
    opts = ", ".join(repr(t) for t in result.option_texts) or "(none)"
    return (
        f"Auto special-terms: no option selected for CSV Term {months_key} months. "
        f"Options: {opts}"
    )
