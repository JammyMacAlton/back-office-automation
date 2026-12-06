"""CK-A-14 — live contract/policy Status from Details (read-only)."""
from __future__ import annotations

import logging
import re
from typing import Callable

logger = logging.getLogger(__name__)

STATUS_INPUT_ID = "ctl00_ContentPlaceHolder1_DetailsFormView_txtStatus"

READ_STATUS_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const el = document.getElementById(arguments[0]);
if (!el) return '';
return norm(el.value || el.getAttribute('value') || el.textContent);
"""

_CANCELED_RE = re.compile(r"cancel", re.I)


def read_contract_status(driver) -> str:
    """Read Status from Details readonly input (e.g. Active, Canceled)."""
    raw = driver.execute_script(READ_STATUS_JS, STATUS_INPUT_ID) or ""
    return str(raw).strip()


def status_is_canceled(status_live: str) -> bool:
    """True when CRM status text indicates cancellation (tally only)."""
    text = str(status_live or "").strip()
    return bool(text and _CANCELED_RE.search(text))


def evaluate_contract_status(status_live: str) -> dict[str, str]:
    """Return live status for COMPLETE — informational, not a pass/fail finding."""
    live = str(status_live or "").strip()
    if not live:
        return {
            "ContractStatus_Live": "",
            "ContractStatus_Result": "N/A",
            "ContractStatus_Finding": "",
            "ContractStatus_Check": "",
        }
    return {
        "ContractStatus_Live": live,
        "ContractStatus_Result": "OK",
        "ContractStatus_Finding": "",
        "ContractStatus_Check": live,
    }


def run_ck_a_contract_status_check(
    driver,
    *,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, str]:
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    live = read_contract_status(driver)
    verdict = evaluate_contract_status(live)
    _log(f"CK-A-14 contract status live={live!r}")
    return verdict
