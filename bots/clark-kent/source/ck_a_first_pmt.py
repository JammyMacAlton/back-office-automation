"""CK-A-09 — live Effective Date vs First Payment Date (+1 calendar month)."""
from __future__ import annotations

import calendar
import logging
from datetime import date, datetime
from typing import Any, Callable

from payment_core import (
    _read_first_payment_date,
    dates_fuzzy_equal,
    normalize_financing_tab_date,
)

logger = logging.getLogger(__name__)

EFFECTIVE_DATE_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtEffectiveDate"
FINDING_FIRST_PMT_WRONG = "First payment date wrong"

READ_EFFECTIVE_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const el = document.getElementById(arguments[0]);
if (!el) return '';
return norm(el.value || el.getAttribute('value') || el.textContent);
"""


def read_effective_date(driver) -> str:
    """Read Effective Date from Details (main policy page) readonly input."""
    raw = driver.execute_script(READ_EFFECTIVE_JS, EFFECTIVE_DATE_INPUT_ID) or ""
    return str(raw).strip()


def _to_date(raw: str) -> date | None:
    normalized = normalize_financing_tab_date(raw)
    if not normalized:
        return None
    try:
        return datetime.strptime(normalized, "%m/%d/%Y").date()
    except ValueError:
        return None


def _add_one_calendar_month(value: date) -> date:
    """Same day next month; clamp to last day (e.g. Jan 31 → Feb 28/29)."""
    month = value.month + 1
    year = value.year
    if month > 12:
        month = 1
        year += 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(value.day, last_day))


def expected_first_pmt_from_effective(raw: str) -> str:
    """Effective Date + 1 calendar month → M/D/YYYY (blank if unparseable)."""
    dt = _to_date(raw)
    if dt is None:
        return ""
    rolled = _add_one_calendar_month(dt)
    return f"{rolled.month}/{rolled.day}/{rolled.year}"


def future_first_pmt_from_effective(
    raw: str,
    *,
    today: date | None = None,
) -> str:
    """Next First Pmt on or after today: Effective + 1 mo, then +1 mo until not before today."""
    dt = _to_date(raw)
    if dt is None:
        return ""
    today = today or date.today()
    candidate = _add_one_calendar_month(dt)
    while candidate < today:
        candidate = _add_one_calendar_month(candidate)
    return f"{candidate.month}/{candidate.day}/{candidate.year}"


def evaluate_first_pmt_check(
    effective_raw: str,
    live_first_raw: str,
    *,
    today: date | None = None,
) -> dict[str, str]:
    """Compare live First Pmt to Effective Date + 1 calendar month.

    2026-11-04 (Owner): no roll forward to today - a back-dated batch (e.g. a whole month of sales) was
    flagging correct first payments (9/30 sale, 10/30 first pmt -> 'should be 11/30'). ``today`` is
    accepted for older callers and ignored."""
    effective = normalize_financing_tab_date(effective_raw) or str(effective_raw or "").strip()
    live = normalize_financing_tab_date(live_first_raw) or str(live_first_raw or "").strip()
    expected = expected_first_pmt_from_effective(effective_raw)

    base = {
        "EffectiveDate_Live": effective,
        "FirstPmt_Live": live,
        "FirstPmt_Expected": expected,
        "FirstPmt_Wrong": "",
        "FirstPmt_Correct": "",
        "FirstPmt_Result": "Unknown",
        "FirstPmt_Finding": "",
        "PaymentDate_Match": "",
    }
    if not effective or not expected:
        return base
    if not live:
        return base

    if dates_fuzzy_equal(live, expected):
        base["FirstPmt_Result"] = "OK"
        base["PaymentDate_Match"] = "True"
        return base

    base["FirstPmt_Result"] = "Incorrect"
    base["FirstPmt_Finding"] = FINDING_FIRST_PMT_WRONG
    base["FirstPmt_Wrong"] = live
    base["FirstPmt_Correct"] = expected
    base["PaymentDate_Match"] = "False"
    return base


def run_ck_a_first_pmt_check(
    driver,
    *,
    effective_date: str | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """CK-A-09: Effective Date (Details) vs First Pmt (Financing).

    Pass ``effective_date`` when already read on Details before navigating away.
    """
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    driver.switch_to.default_content()
    if effective_date is None:
        effective = read_effective_date(driver)
    else:
        effective = str(effective_date or "").strip()
    _log(f"CK-A-09 Effective Date live={effective!r}")

    live_first = _read_first_payment_date(driver, report=_log)
    verdict = evaluate_first_pmt_check(effective, live_first)
    _log(
        f"CK-A-09 First Pmt check result={verdict.get('FirstPmt_Result')} "
        f"live={verdict.get('FirstPmt_Live')!r} expected={verdict.get('FirstPmt_Expected')!r} "
        f"finding={verdict.get('FirstPmt_Finding')!r}"
    )
    return verdict
