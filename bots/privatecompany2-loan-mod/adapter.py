"""
PrivateCompany2 Loan Mod — Command Center adapter.

Runs PrivateCompany2 loan-modification discount applies from the hub (shared queue + RAM Efficiency).
Never launches PrivateCompany2 Loan Mod.exe.
"""

from __future__ import annotations

import sys
from pathlib import Path

_BOT_ROOT = Path(__file__).resolve().parent
_SOURCE = _BOT_ROOT / "source"
_HUB_ROOT = _BOT_ROOT.parent.parent
if str(_HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(_HUB_ROOT))

from command_center.framework_bot_adapter import FrameworkBotAdapter, _job_bool  # noqa: E402

BOT_ID = "privatecompany2-loan-mod"
PROGRESS_STALL_AFTER_SEC = 300.0  # Owner chose 300 s on 2026-11-25


def _counters(st: dict, stats: dict) -> dict:
    return {
        "Total": st["total_jobs"],
        "Attempted": len(st["results"]),
        "Remaining": max(0, st["total_jobs"] - len(st["results"])),
        "Applied": stats.get("success", 0),
        "Already Applied": stats.get("already_applied", 0),
        "No First Payment": stats.get("no_first_payment", 0),
        "Escalation": stats.get("escalation_account", 0),
        "Over Cap Limited Price": stats.get("over_cap", 0),
        "Needs Review": stats.get("needs_review", 0),
        "Errors": stats.get("error", 0),
    }


def _finish_summary(st: dict, stats: dict) -> str:
    attempted = len(st["results"])
    return (
        f"Finished — {attempted}/{st['total_jobs']} attempted. "
        f"Applied {stats.get('success', 0)}, "
        f"Already Applied {stats.get('already_applied', 0)}, "
        f"No First Payment {stats.get('no_first_payment', 0)}, "
        f"Escalation {stats.get('escalation_account', 0)}, "
        f"Over Cap Limited Price {stats.get('over_cap', 0)}, "
        f"Needs Review {stats.get('needs_review', 0)}, "
        f"Errors {stats.get('error', 0)}"
    )


class PrivateCompany2LoanModAdapter(FrameworkBotAdapter):
    """Forwards the 'Allow payments over the escalation cap limited price (up to the PrivateCompany2 cap limited price)' toggle and worker log lines."""

    def _extra_worker_kwargs(self, job: dict) -> dict:
        return {
            "allow_over_escalation_limit": _job_bool(job, "allow_over_escalation_limit", False),
            # v1.2.13: only the PC2 chain's PrivateCompany2 Mail-In step sets this (Command Center default OFF).
            "ignore_same_day_declined": _job_bool(job, "ignore_same_day_declined", False),
        }

    def start(self, job: dict, event_queue) -> str:
        # 2026-11-25: the framework default (90 s with no finished loan) fired while both
        # workers were still mid-loan (~110 s each with a retry) and discarded 3 queued loans.
        if not job.get("progress_stall_after_sec"):
            job["progress_stall_after_sec"] = PROGRESS_STALL_AFTER_SEC
        return super().start(job, event_queue)

    def _handle_raw(self, st: dict, ev: dict, emit) -> None:
        if ev.get("type") == "log" and ev.get("message"):
            emit({"type": "log", "message": str(ev["message"])})
            return
        super()._handle_raw(st, ev, emit)


adapter = PrivateCompany2LoanModAdapter(
    bot_id=BOT_ID,
    name="PrivateCompany2 Loan Mod",
    bot_root=_BOT_ROOT,
    source_dir=_SOURCE,
    chain_modules=["payment_core", "twilio_notify", "email_notify"],
    chain_namespace="privatecompany2_loan_mod",
    capabilities=[
        "privatecompany2_loan_mod",
        "csv_loan_amount_input",
        "apply_discount_as_payment",
        "ram_efficiency_workers",
        "allow_same_day_apply",
        "ignore_same_day_declined",
    ],
    complete_suffix="_COMPLETE_LOANMOD.csv",
    item_label="loan(s)",
    result_id_keys=("loan_id", "Loan ID"),
    archive_names=("payment_results.csv",),
    counter_builder=_counters,
    finish_summary=_finish_summary,
    csv_required_msg="Loan Id + Amount + Dealer CSV is required.",
    empty_csv_msg="CSV has no loan rows to process.",
)
