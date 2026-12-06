"""Shared queue-worker event helpers for payment_core framework bots."""

from __future__ import annotations

from typing import Any


def payment_item_id(payment: dict | None) -> str:
    if not payment:
        return ""
    for key in ("quote_id", "QuoteId", "Quote ID", "loan_id", "Loan Id", "Loan ID"):
        val = payment.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def payment_row_id(payment: dict | None) -> str:
    """Queue row id — quote (or loan) plus normalized pmt date when present."""
    base = payment_item_id(payment)
    if not payment or not base:
        return ""
    for key in ("payment_date_normalized", "payment_date", "Pmt Date", "Payment Date"):
        raw = payment.get(key)
        if raw is not None and str(raw).strip():
            return f"{base}|{str(raw).strip()}"
    return base


def emit_task_claimed(event_queue, worker_id: int, payment: dict) -> None:
    row_id = payment_row_id(payment)
    display_id = payment_item_id(payment)
    event_queue.put(
        {
            "type": "task_claimed",
            "worker_id": worker_id,
            "row_id": row_id,
            "quote_id": display_id,
            "loan_id": display_id,
        }
    )


def emit_task_release(event_queue, worker_id: int, payment: dict | None) -> None:
    row_id = payment_row_id(payment)
    if not row_id:
        return
    display_id = payment_item_id(payment)
    event_queue.put(
        {
            "type": "task_release",
            "worker_id": worker_id,
            "row_id": row_id,
            "quote_id": display_id,
            "loan_id": display_id,
        }
    )


def emit_worker_error(
    event_queue,
    worker_id: int,
    error: Any,
    current_payment: dict | None,
) -> None:
    row_id = payment_row_id(current_payment)
    display_id = payment_item_id(current_payment)
    event_queue.put(
        {
            "type": "worker_error",
            "worker_id": worker_id,
            "error": str(error),
            "row_id": row_id,
            "quote_id": display_id,
            "loan_id": display_id,
        }
    )
