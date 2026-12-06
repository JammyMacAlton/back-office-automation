"""Parse COMPLETE result CSVs and explain outcomes for the UI and run feedback."""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

# (substring match on lowered message, human cause)
_CAUSE_RULES: tuple[tuple[str, str], ...] = (
    (
        "ddladdress has no selectable address",
        "Policy/contact has no real address on file for the payment-method form "
        "(only --Manage Addresses--). Add an address in PrivateCompany1, then re-run this QuoteId.",
    ),
    (
        "duplicate card of quoteid",
        "Same card (name + number + expiry) appears again in this file for another QuoteId "
        "(multi-vehicle). Only the first QuoteId is applied; different cards still apply.",
    ),
    (
        "same card already applied",
        "Same card (name + number + expiry) was already added earlier in this run "
        "for another QuoteId (multi-vehicle). Different cards for the same customer still apply.",
    ),
    (
        "same card currently being applied",
        "Another worker is already adding this exact same card for a different QuoteId in this run.",
    ),
    (
        "stale element",
        "PrivateCompany1 refreshed the page while the bot was mid-click (common on Add/Edit). "
        "Usually transient - re-run that QuoteId.",
    ),
    (
        "timed out receiving message from renderer",
        "Chrome stopped responding (heavy CRM page or too many workers). "
        "Lower worker count or re-run the failed rows.",
    ),
    (
        "timeout: timed out",
        "A browser/page wait timed out. Often Add/Edit or a slow policy load - retry the row.",
    ),
    (
        "invalid session",
        "The browser session died mid-run. The bot tries to restart; re-run any still-failed rows.",
    ),
    (
        "txtnote not found",
        "History note dialog opened late or not at all - #txtNote never appeared in HistoryDialog.",
    ),
    (
        "btnsave",
        "Could not click Save on the History note dialog (#btnSave).",
    ),
    (
        "could not find history add note",
        "Yellow Add Note control on the History tab was not found (tab may not have loaded).",
    ),
    (
        "financing tab",
        "Could not open the Financing tab on the policy page.",
    ),
    (
        "contact.aspx",
        "Opened Contact instead of Policy - wrong URL or redirect. Check QuoteId.",
    ),
    (
        "missing quoteid",
        "Input row had no QuoteId.",
    ),
    (
        "login failed",
        "CRM login failed - check username/password in config.txt.",
    ),
    (
        "cc row needs",
        "CC row is missing required fields (e.g. Expire Month / Expire Year or card number).",
    ),
    (
        "ach rows need",
        "ACH row is missing Transit #, Account #, and/or Bank.",
    ),
    (
        "ach source type",
        "ACH was selected but ACH Source Type (or related fields) was missing/invalid.",
    ),
    (
        "both ach source type and cc source type",
        "Row had both ACH and CC columns filled without a clear Payment Type - bot applied ACH.",
    ),
    (
        "history note failed",
        "Payment method may have saved, but the History note step failed afterward.",
    ),
    (
        "privatecompany-auto-option-missing",
        "Metal Plans Only — no PrivateCompany Auto in Change Coverage (metal/VSC plans only). "
        "Manual review; do not re-run as a conversion error.",
    ),
    (
        "metal plans only",
        "Metal Plans Only — PrivateCompany Auto is not available for this policy.",
    ),
    (
        "message:",
        "Empty Selenium error text - often a short timeout while opening Add/Edit Payment Method.",
    ),
    (
        "could not open upload form",
        "PrivateCompany2 upload form did not open for this loan. Check dealer_slug / loan id, then re-run.",
    ),
    (
        "recording no longer exists",
        "Recording no longer exists at this link. Get a fresh recording URL for this Loan ID.",
    ),
    (
        "download failed",
        "Recording download from the Link URL failed. Check the link, then re-run this Loan ID.",
    ),
    (
        "missing loan id or link",
        "CSV row was missing Loan ID or Link.",
    ),
    (
        "chrome session lost",
        "Chrome died mid-upload. The bot restarts the browser; re-run any still-failed loans.",
    ),
    (
        "upload failed",
        "Upload to PrivateCompany2 as Dealer Recording did not succeed after retries.",
    ),
)

_ERROR_STATUSES = {"error", "failed", "failure", "skipped"}
_PAYMENT_EXPLAIN_STATUSES = {
    "error",
    "failed",
    "failure",
    "skipped",
    "declined",
    "already_attempted",
    "already_paid",
    "escalation_account",
    "insufficient_funds",
    "expired_card",
    "invalid_card",
}
_SKIP_STATUSES = {"already_paid", "already_attempted", "escalation_account", "skipped"}
_PROBLEM_STATUSES = {
    "error",
    "failed",
    "failure",
    "fail",
    "declined",
    "insufficient_funds",
    "expired_card",
    "invalid_card",
}
_METAL_PLANS_STATUSES = {"metal plans", "metal_plans"}
_SHARED_RULES_PATH = "bots/_shared/payment_error_rules.json"


def _bots_root() -> Path:
    return hub_root() / "bots"


def _load_json_rules(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=32)
def load_error_rules(bot_folder: str | None) -> dict[str, Any]:
    """Merge bot override, shared payment pack, and built-in fallback rules."""
    bot_rules: list[dict[str, Any]] = []
    shared_rules: list[dict[str, Any]] = []
    explain_statuses: list[str] | None = None

    shared_path = _bots_root() / "_shared" / "payment_error_rules.json"
    shared_data = _load_json_rules(shared_path)
    shared_rules = list(shared_data.get("rules") or [])
    explain_statuses = list(shared_data.get("explain_statuses") or [])

    if bot_folder:
        bot_path = _bots_root() / bot_folder / "error_rules.json"
        bot_data = _load_json_rules(bot_path)
        bot_rules = list(bot_data.get("rules") or [])
        if bot_data.get("explain_statuses"):
            explain_statuses = list(bot_data["explain_statuses"])

    merged_rules: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for rule in bot_rules + shared_rules:
        if not isinstance(rule, dict):
            continue
        match = str(rule.get("match") or "").strip().lower()
        cause = str(rule.get("cause") or "").strip()
        if not match or not cause:
            continue
        status_filter = str(rule.get("status") or "").strip().lower()
        key = (match, status_filter)
        if key in seen:
            continue
        seen.add(key)
        merged_rules.append(
            {
                "match": match,
                "cause": cause,
                "status": status_filter,
                "category": str(rule.get("category") or "").strip(),
            }
        )

    for needle, cause in _CAUSE_RULES:
        key = (needle.lower(), "")
        if key in seen:
            continue
        seen.add(key)
        merged_rules.append({"match": needle.lower(), "cause": cause, "status": "", "category": ""})

    if not explain_statuses:
        explain_statuses = sorted(_PAYMENT_EXPLAIN_STATUSES)

    return {
        "rules": merged_rules,
        "explain_statuses": [s.lower() for s in explain_statuses],
    }


def _explain_statuses_for(bot_folder: str | None) -> set[str]:
    if bot_folder:
        return set(load_error_rules(bot_folder).get("explain_statuses") or [])
    return set(_ERROR_STATUSES)


def _is_metal_plans_row(row: dict[str, str]) -> bool:
    status = (row.get("Status") or row.get("status") or "").strip().lower().replace(" ", "_")
    if status in _METAL_PLANS_STATUSES:
        return True
    blob = " ".join(
        str(row.get(key) or "")
        for key in (
            "Coverage Step",
            "coverage_step",
            "Error Detail",
            "error_detail",
            "Message",
            "message",
            "Audit Trail",
            "audit_trail",
        )
    ).lower()
    if "metal plans only" in blob:
        return True
    if "privatecompany-auto-option-missing" in blob:
        return True
    return False


def _record_id(row: dict[str, str]) -> str:
    for key in (
        "loan_id",
        "Loan ID",
        "LoanId",
        "QuoteId",
        "quote_id",
        "Quote ID",
    ):
        val = (row.get(key) or "").strip()
        if val:
            return val
    return ""


def _row_message(row: dict[str, str]) -> str:
    return (
        row.get("Error Detail")
        or row.get("error_detail")
        or row.get("result")
        or row.get("Result")
        or row.get("Message")
        or row.get("message")
        or row.get("error_message")
        or row.get("Error Message")
        or ""
    ).strip()


def _normalize_reason(message: str, status: str = "") -> str:
    msg = (message or "").strip()
    if not msg:
        return (status or "unknown").strip() or "unknown"
    head = msg.split(" · ", 1)[0].strip()
    head = re.sub(r"\s+", " ", head)
    if len(head) > 80:
        head = head[:77] + "..."
    return head or msg[:80]


def explain_error(message: str, status: str = "", bot_folder: str | None = None) -> str:
    """Return a plain-English cause for a COMPLETE Message / Status."""
    msg = (message or "").strip()
    st = (status or "").strip().lower()
    if st in {"metal plans", "metal_plans"}:
        return (
            "Metal Plans Only — PrivateCompany Auto is not available in Change Coverage for this policy."
        )
    if st == "skipped" and not msg:
        return "Row was skipped (usually missing QuoteId/Loan ID or filtered out)."
    if not msg:
        return "No detail was recorded for this error."

    low = msg.lower()
    rules = load_error_rules(bot_folder).get("rules") or []
    for rule in rules:
        needle = str(rule.get("match") or "")
        status_filter = str(rule.get("status") or "").strip().lower()
        if status_filter and status_filter != st:
            continue
        if needle and needle in low:
            return str(rule.get("cause") or "")

    if st == "skipped":
        return msg
    if st in {"failure", "failed"}:
        return (
            "See the raw message for detail. If it keeps happening on the same "
            "Loan ID / QuoteId, re-run that row alone."
        )
    return (
        "See the raw message for detail. If it keeps happening on the same "
        "QuoteId / Loan ID, re-run that row alone."
    )


def _outcome_row(
    row: dict[str, str],
    *,
    status: str,
    message: str,
    bot_folder: str | None,
) -> dict[str, str]:
    record_id = _record_id(row)
    return {
        "quote_id": record_id,
        "record_id": record_id,
        "status": status,
        "message": message,
        "cause": explain_error(message, status, bot_folder),
        "timestamp": (
            row.get("Timestamp")
            or row.get("timestamp")
            or row.get("processed_at")
            or ""
        ).strip(),
    }


def read_run_outcomes(path: str | Path, bot_folder: str | None = None) -> dict[str, Any]:
    """Read a COMPLETE CSV and return explained rows for configured statuses."""
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {p}", "errors": [], "count": 0}

    try:
        with p.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
            rows = list(csv.DictReader(handle))
    except OSError as exc:
        return {"ok": False, "error": str(exc), "errors": [], "count": 0}

    # NEW CONVERSION BOT / PCA write Status=FAIL; always explain those rows.
    explain_statuses = _explain_statuses_for(bot_folder) | {"fail"}
    out: list[dict[str, str]] = []
    for row in rows:
        status = (row.get("Status") or row.get("status") or "").strip()
        if _is_metal_plans_row(row):
            message = "Metal Plans Only"
            out.append(
                _outcome_row(row, status="Metal Plans", message=message, bot_folder=bot_folder)
            )
            continue
        if status.lower() not in explain_statuses:
            continue
        message = _row_message(row)
        out.append(_outcome_row(row, status=status, message=message, bot_folder=bot_folder))

    return {
        "ok": True,
        "path": str(p),
        "errors": out,
        "count": len(out),
        "total_rows": len(rows),
        "bot_folder": bot_folder or "",
    }


def read_run_errors(path: str | Path, bot_folder: str | None = None) -> dict[str, Any]:
    """Backward-compatible alias — uses extended outcomes when bot_folder is set."""
    return read_run_outcomes(path, bot_folder=bot_folder)


def summarize_outcome_messages(
    path: str | Path,
    bot_folder: str | None = None,
    *,
    top_n: int = 5,
) -> dict[str, list[dict[str, Any]]]:
    """Group messages into top skip and problem reasons for run_summary / feedback."""
    p = Path(path)
    if not p.is_file():
        return {"top_skip_reasons": [], "top_error_reasons": []}

    skip_counter: Counter[str] = Counter()
    error_counter: Counter[str] = Counter()
    try:
        with p.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
            for row in csv.DictReader(handle):
                status = (row.get("Status") or row.get("status") or "").strip().lower()
                message = _row_message(row)
                reason = _normalize_reason(message, status)
                if status in _SKIP_STATUSES:
                    skip_counter[reason] += 1
                elif status in _PROBLEM_STATUSES:
                    error_counter[reason] += 1
    except OSError:
        return {"top_skip_reasons": [], "top_error_reasons": []}

    def _top(counter: Counter[str]) -> list[dict[str, Any]]:
        return [
            {"reason": reason, "count": count}
            for reason, count in counter.most_common(top_n)
        ]

    return {
        "top_skip_reasons": _top(skip_counter),
        "top_error_reasons": _top(error_counter),
    }


_REVIEW_ERROR_STATUSES = {"error", "failed", "failure", "fail", "metal plans", "metal_plans"}
_REVIEW_DECLINE_STATUSES = {"declined", "insufficient_funds", "expired_card", "invalid_card"}


def _status_counts_from_csv(path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    try:
        with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
            for row in csv.DictReader(handle):
                if _is_metal_plans_row(row):
                    status = "Metal Plans"
                else:
                    status = (row.get("Status") or row.get("status") or "").strip() or "(blank)"
                counts[status] = counts.get(status, 0) + 1
    except OSError:
        pass
    return counts


def _load_run_summary_json(csv_path: Path) -> dict[str, Any]:
    summary_path = csv_path.parent / "run_summary.json"
    if not summary_path.is_file():
        return {}
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _bot_version_from_manifest(bot_folder: str | None) -> str:
    if not bot_folder:
        return ""
    manifest = _bots_root() / bot_folder / "bot_manifest.json"
    if not manifest.is_file():
        return ""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(data.get("version") or "")


def _find_anomalies(csv_path: Path, bot_folder: str | None, summary: dict[str, Any]) -> list[str]:
    if bot_folder != "PrivateCompany2 Collection Cron":
        return []
    log_dir = csv_path.parent
    logs = sorted(log_dir.glob("worker_*.log"))
    if not logs:
        runs_dir = str(summary.get("runs_dir") or "").strip()
        if runs_dir:
            runs_path = Path(runs_dir)
            if runs_path.is_dir():
                logs = sorted(runs_path.glob("worker_*.log"))
    if not logs:
        return []
    try:
        from sync_run_feedback import detect_charge_after_history_scan
    except ImportError:
        from command_center.sync_run_feedback import (  # type: ignore[no-redef]
            detect_charge_after_history_scan,
        )
    return detect_charge_after_history_scan(logs)


def _cap_tab_rows(
    rows: list[dict[str, str]],
    *,
    cap: int,
) -> tuple[list[dict[str, str]], int]:
    return rows[:cap], len(rows)


def read_run_review(
    path: str | Path,
    bot_folder: str | None = None,
    *,
    tab: str = "errors",
) -> dict[str, Any]:
    """Payment-bot run review payload: summary header + capped tab rows."""
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {p}"}

    outcomes = read_run_outcomes(p, bot_folder=bot_folder)
    if not outcomes.get("ok"):
        return outcomes

    summary_json = _load_run_summary_json(p)
    status_counts = dict(summary_json.get("status_counts") or {})
    if not status_counts:
        status_counts = _status_counts_from_csv(p)

    grouped = summarize_outcome_messages(p, bot_folder=bot_folder)
    top_skip = list(summary_json.get("top_skip_reasons") or grouped.get("top_skip_reasons") or [])
    top_errors = list(summary_json.get("top_error_reasons") or grouped.get("top_error_reasons") or [])

    all_rows = outcomes.get("errors") or []
    errors_rows: list[dict[str, str]] = []
    skips_rows: list[dict[str, str]] = []
    declines_rows: list[dict[str, str]] = []

    for row in all_rows:
        st = (row.get("status") or "").strip().lower().replace(" ", "_")
        if st in _REVIEW_ERROR_STATUSES or st == "metal_plans":
            errors_rows.append(row)
        elif st in _SKIP_STATUSES:
            skips_rows.append(row)
        elif st in _REVIEW_DECLINE_STATUSES:
            declines_rows.append(row)

    errors_shown, errors_total = _cap_tab_rows(errors_rows, cap=50)
    skips_shown, skips_total = _cap_tab_rows(skips_rows, cap=50)
    declines_shown, declines_total = _cap_tab_rows(declines_rows, cap=25)

    anomalies = _find_anomalies(p, bot_folder, summary_json)
    tab_key = (tab or "errors").strip().lower()
    active_rows = {
        "errors": errors_shown,
        "skips": skips_shown,
        "declines": declines_shown,
    }.get(tab_key, errors_shown)

    return {
        "ok": True,
        "path": str(p),
        "bot_folder": bot_folder or "",
        "bot_version": str(summary_json.get("bot_version") or "")
        or _bot_version_from_manifest(bot_folder),
        "machine": str(summary_json.get("machine") or ""),
        "finished_at": str(summary_json.get("finished_at") or ""),
        "results_path": str(p.parent),
        "status_counts": status_counts,
        "top_skip_reasons": top_skip,
        "top_error_reasons": top_errors,
        "anomalies": anomalies[:12],
        "anomaly_total": len(anomalies),
        "tab_counts": {
            "errors": errors_total,
            "skips": skips_total,
            "declines": declines_total,
        },
        "tab_caps": {"errors": 50, "skips": 50, "declines": 25},
        "active_tab": tab_key,
        "rows": active_rows,
        "tabs": {
            "errors": {
                "rows": errors_shown,
                "total": errors_total,
                "shown": len(errors_shown),
                "cap": 50,
            },
            "skips": {
                "rows": skips_shown,
                "total": skips_total,
                "shown": len(skips_shown),
                "cap": 50,
            },
            "declines": {
                "rows": declines_shown,
                "total": declines_total,
                "shown": len(declines_shown),
                "cap": 25,
            },
        },
    }
