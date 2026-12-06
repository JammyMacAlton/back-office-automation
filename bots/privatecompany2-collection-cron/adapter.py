"""
PrivateCompany2 Collection Cron — Command Center adapter.

Runs PrivateCompany2 collection payments from the hub (shared queue + RAM Efficiency).
Never launches PrivateCompany2 Collection Cron.exe.
"""

from __future__ import annotations

import sys
from pathlib import Path

_BOT_ROOT = Path(__file__).resolve().parent
_SOURCE = _BOT_ROOT / "source"
_HUB_ROOT = _BOT_ROOT.parent.parent
if str(_HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(_HUB_ROOT))

from command_center.framework_bot_adapter import FrameworkBotAdapter  # noqa: E402

if str(_SOURCE) not in sys.path:
    sys.path.insert(0, str(_SOURCE))

import payment_core  # noqa: E402

BOT_ID = "privatecompany2-collection-cron"


def _counters(st: dict, stats: dict) -> dict:
    return {
        "Total": st["total_jobs"],
        "Attempted": len(st["results"]),
        "Remaining": max(0, st["total_jobs"] - len(st["results"])),
        "Captured": stats.get("success", 0),
        "Already Paid": stats.get("already_paid", 0),
        "Already Attempted": stats.get("already_attempted", 0),
        "Declined": stats.get("declined", 0),
        "Expired": stats.get("expired_card", 0),
        "Insufficient": stats.get("insufficient_funds", 0),
        "Escalation": stats.get("escalation_account", 0),
        "Errors": stats.get("error", 0),
        "Needs Review": stats.get("needs_review", 0),
        "Error Opening Page": stats.get("error_opening_page", 0),
    }


def _finish_summary(st: dict, stats: dict) -> str:
    attempted = len(st["results"])
    captured = stats.get("success", 0)
    amount = stats.get("captured_amount", 0)
    return (
        f"Finished — {attempted}/{st['total_jobs']} attempted. "
        f"Captured {captured} (${amount:,.2f}), "
        f"Already Paid {stats.get('already_paid', 0)}, "
        f"Already Attempted {stats.get('already_attempted', 0)}, "
        f"Declined {stats.get('declined', 0)}, "
        f"Escalation {stats.get('escalation_account', 0)}, "
        f"Errors {stats.get('error', 0)}, "
        f"Needs Review {stats.get('needs_review', 0)}, "
        f"Error Opening Page {stats.get('error_opening_page', 0)}"
    )


def _after_result(st: dict, result: dict, emit) -> None:
    """Surface a WARN the chain can see if no-answer Submits exceed 10% after 100 loans."""
    payment_core.maybe_emit_no_answer_rate_alert(st, emit=emit)


adapter = FrameworkBotAdapter(
    bot_id=BOT_ID,
    name="PrivateCompany2 Collection Cron",
    bot_root=_BOT_ROOT,
    source_dir=_SOURCE,
    chain_modules=["payment_core", "twilio_notify", "email_notify"],
    chain_namespace="privatecompany2_collection_cron",
    capabilities=["privatecompany2_collection_cron", "csv_payment_input", "ram_efficiency_workers"],
    complete_suffix="_COMPLETE_COLLECTION.csv",
    item_label="loan(s)",
    result_id_keys=("loan_id", "Loan ID"),
    archive_names=("payment_results.csv",),
    counter_builder=_counters,
    finish_summary=_finish_summary,
    csv_required_msg="Loan Id + Amount + Dealer CSV is required.",
    empty_csv_msg="CSV has no loan rows to process.",
    retry_transient_errors=payment_core.is_transient_collection_error,
    result_callback=_after_result,
)
