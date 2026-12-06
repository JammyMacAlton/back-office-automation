"""
Renderer timeout recovery for PrivateCompany1 CRM payment workers.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable


def is_transient_apply_error(message: str) -> bool:
    msg = (message or "").lower()
    markers = (
        "timed out receiving message from renderer",
        "timed out waiting for page element",
        "activate scheduled payments",
        "read timed out",
        "timeoutexception",
        "click intercepted",
        "elementclickinterceptedexception",
        "add payment dialog",
        "check number field",
        "payment type dropdown",
        "save payment button",
        "grid or add payment control not ready",
        "httpconnectionpool",
        "no such window",
        "web view not found",
        "invalid session id",
        "session deleted",
        "not connected to devtools",
        "admin menu item not found",
        "change coverage level panel did not load",
        "post-save coverage verify failed",
        "no coverage rows",
        "grid still shows products",
        "grid loaded empty",
        "contract search retry",
        "txtcontractnum missing",
        "admin login server error",
        "sql timeout",
        "wait operation timed out",
        "execution timeout expired",
        "validateuser",
        # CK-2 confirmed the click, then the follow-up read timed out.
        "settle failed after ck-2",
        "settle after timeout failed",
        "re-confirm failed before ck-4",
    )
    return any(marker in msg for marker in markers)


def is_renderer_timeout(message: str) -> bool:
    return is_transient_apply_error(message)


_STEP_OUTCOME_KEYS = (
    "pif_outcome",
    "ck2_outcome",
    "ck8_outcome",
    "ck7_outcome",
    "ck4_outcome",
    "ck3_outcome",
    "first_pmt_outcome",
    "ck6_outcome",
    "ck5_outcome",
    "ck9_outcome",
)


def is_transient_partial(result: dict) -> bool:
    """True when a partial row failed any CK step on a retryable flake.

    CK-2 read timeouts and CK-6 renderer timeouts are the usual production
    partials. They used to stop after one pass because only CK-7/CK-9
    partials were eligible.
    """
    if str(result.get("status") or "").lower() != "partial":
        return False
    msg = str(result.get("message") or "")
    if is_transient_apply_error(msg):
        return True
    for key in _STEP_OUTCOME_KEYS:
        outcome = str(result.get(key) or "")
        if outcome.lower().startswith("error") and is_transient_apply_error(outcome):
            return True
    return False


def is_transient_ck79_partial(result: dict) -> bool:
    """True when a partial row failed on CK-9 or CK-7 with a retryable flake."""
    if not is_transient_partial(result):
        return False
    ck9 = str(result.get("ck9_outcome") or "")
    ck7 = str(result.get("ck7_outcome") or "")
    return ck9.startswith("error") or ck7.startswith("error")


def _should_retry_result(result: dict) -> bool:
    status = str(result.get("status") or "").lower()
    msg = str(result.get("message") or "")
    if status in ("error", "failure") and is_transient_apply_error(msg):
        return True
    return is_transient_partial(result)


def run_with_renderer_failsafe(
    work_fn: Callable[[], dict],
    *,
    refresh_fn: Callable[[], bool] | None = None,
    restart_fn: Callable[[], None] | None = None,
    logger: logging.Logger | None = None,
    item_label: str = "row",
) -> dict:
    """
    Run one job; on transient error or any transient partial: refresh+retry, then restart.
    Never raises for renderer timeouts — returns error/partial result dict.
    """
    log = logger or logging.getLogger(__name__)

    def _error(msg: str) -> dict:
        return {"status": "error", "message": msg}

    def _retry_after_failure(first: dict) -> dict:
        if is_transient_partial(first):
            log.warning(
                "PARTIAL with transient step error on %s — refresh + full pipeline retry",
                item_label,
            )
        else:
            log.warning(
                "Transient browser timeout on %s — refresh + retry",
                item_label,
            )
        time.sleep(3.0)
        if refresh_fn and refresh_fn():
            try:
                retry = work_fn()
                if not _should_retry_result(retry):
                    return retry
            except Exception as exc:
                log.warning("Retry after refresh failed: %s", exc)

        if restart_fn:
            log.warning(
                "Transient failure persists on %s — restarting browser + full pipeline retry",
                item_label,
            )
            try:
                restart_fn()
                time.sleep(2.0)
                return work_fn()
            except Exception as exc:
                log.exception("Restart retry failed: %s", exc)
                return _error(str(exc))
        return first

    try:
        result = work_fn()
    except Exception as exc:
        log.exception("Unhandled error on %s: %s", item_label, exc)
        return _error(str(exc))

    if not _should_retry_result(result):
        return result
    return _retry_after_failure(result)
