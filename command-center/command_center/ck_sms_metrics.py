"""Clark Kent per-step SMS metrics — stdlib only (no Selenium import chain)."""

from __future__ import annotations


def _ck_outcome_done(outcome: str) -> bool:
    text = str(outcome or "").strip().lower()
    if not text or text.startswith("skipped"):
        return False
    if text == "error" or text.startswith("error"):
        return False
    return text.startswith("done") or text == "done"


def _is_error_outcome(outcome: str) -> bool:
    text = str(outcome or "").strip().lower()
    return text == "error" or text.startswith("error")


def _ck6_outcome_was_written(outcome: str) -> bool:
    """True when CK-6 persisted Next Pmt (not reload-only already-set skip)."""
    text = str(outcome or "").strip().lower()
    if not text or text.startswith("skipped") or text == "error" or text.startswith("error"):
        return False
    if text.startswith("already"):
        return False
    return text.startswith("done")


def _ck_row_step_done(
    row: dict[str, str],
    outcome_key: str,
    *,
    status_key: str = "",
    ran_key: str = "",
) -> bool:
    if _ck_outcome_done(str(row.get(outcome_key) or "")):
        return True
    if status_key:
        status = str(row.get(status_key) or "").strip().lower()
        if status != "done":
            return False
        if ran_key:
            return str(row.get(ran_key) or "").strip().upper() in ("Y", "YES", "1")
        return True
    return False


def _ck_row_remove_done(row: dict[str, str]) -> bool:
    ck4 = str(row.get("ck4_outcome") or "").strip().lower()
    if ck4 == "done":
        return True
    return str(row.get("Remove_Status") or "").strip().lower() == "done"


def _ck_row_step_failed(
    row: dict[str, str],
    outcome_key: str,
    *,
    status_key: str = "",
    ran_key: str = "",
) -> bool:
    if ran_key and str(row.get(ran_key) or "").strip().upper() not in ("Y", "YES", "1"):
        return False
    if _is_error_outcome(str(row.get(outcome_key) or "")):
        return True
    if status_key and str(row.get(status_key) or "").strip().lower() == "error":
        return True
    return False


def _ck_row_remove_failed(row: dict[str, str]) -> bool:
    ran = str(row.get("Remove_Ran") or "").strip().upper() in ("Y", "YES", "1")
    steps = str(row.get("steps_run") or row.get("StepsRun") or "")
    if not ran and "CK-4" not in steps:
        return False
    if str(row.get("Remove_Status") or "").strip().lower() == "error":
        return True
    return str(row.get("ck4_outcome") or "").strip().lower() == "error"


def _ck_row_payment_values(row: dict[str, str]) -> str:
    for key in ("ck3_outcome", "Card_Result"):
        text = str(row.get(key) or "").strip()
        if text:
            return text
    return ""


def summarize_ck_sms_metrics(results: list[dict]) -> list[tuple[str, int]]:
    """Per-step success counts for Clark Kent finish SMS (notes excluded)."""
    counts: dict[str, int] = {
        "finance program updated": 0,
        "finance program failed": 0,
        "loan IDs applied": 0,
        "loan IDs failed": 0,
        "unprocessed removed": 0,
        "unprocessed remove failed": 0,
        "monthly invoice": 0,
        "card on file": 0,
        "card on file failed": 0,
        "first payment dates set": 0,
        "first payment dates failed": 0,
        "next payment dates set": 0,
        "next payment dates failed": 0,
        "PIF to financed": 0,
        "product corrected": 0,
        "product correction failed": 0,
        "admin coverage updated": 0,
        "admin coverage failed": 0,
        "finance payments scheduled": 0,
        "finance payments failed": 0,
    }
    for row in results:
        if _ck_row_step_done(
            row, "ck2_outcome", status_key="Program_Status", ran_key="Program_Ran"
        ):
            counts["finance program updated"] += 1
        elif _ck_row_step_failed(
            row, "ck2_outcome", status_key="Program_Status", ran_key="Program_Ran"
        ):
            counts["finance program failed"] += 1
        if _ck_row_step_done(
            row, "ck8_outcome", status_key="LoanID_Status", ran_key="LoanID_Ran"
        ):
            counts["loan IDs applied"] += 1
        elif _ck_row_step_failed(
            row, "ck8_outcome", status_key="LoanID_Status", ran_key="LoanID_Ran"
        ):
            counts["loan IDs failed"] += 1
        if _ck_row_remove_done(row):
            counts["unprocessed removed"] += 1
        elif _ck_row_remove_failed(row):
            counts["unprocessed remove failed"] += 1

        pay = _ck_row_payment_values(row)
        if pay in ("Monthly Invoice set", "Already Monthly Invoice"):
            counts["monthly invoice"] += 1
        elif pay in ("CC set", "Already CC"):
            counts["card on file"] += 1
        elif pay == "Error" and str(row.get("Card_Ran") or "").strip().upper() in (
            "Y",
            "YES",
            "1",
        ):
            counts["card on file failed"] += 1

        if _ck_row_step_done(
            row, "first_pmt_outcome", status_key="FirstPmt_Status", ran_key="FirstPmt_Ran"
        ):
            counts["first payment dates set"] += 1
        elif _ck_row_step_failed(
            row, "first_pmt_outcome", status_key="FirstPmt_Status", ran_key="FirstPmt_Ran"
        ):
            counts["first payment dates failed"] += 1
        if _ck6_outcome_was_written(str(row.get("ck6_outcome") or "")):
            counts["next payment dates set"] += 1
        elif _ck_row_step_done(
            row, "ck6_outcome", status_key="NextPmt_Status", ran_key="NextPmt_Ran"
        ):
            counts["next payment dates set"] += 1
        next_ran = str(row.get("NextPmt_Ran") or "").strip().upper() in ("Y", "YES", "1")
        if next_ran and (
            str(row.get("NextPmt_Status") or "").strip().lower() == "error"
            or _is_error_outcome(str(row.get("ck6_outcome") or ""))
        ):
            counts["next payment dates failed"] += 1
        if _ck_row_step_done(row, "pif_outcome", status_key="PIF_Status", ran_key="PIF_Ran"):
            counts["PIF to financed"] += 1
        if _ck_row_step_done(
            row, "ck7_outcome", status_key="Product_Status", ran_key="Product_Ran"
        ):
            counts["product corrected"] += 1
        elif _ck_row_step_failed(
            row, "ck7_outcome", status_key="Product_Status", ran_key="Product_Ran"
        ):
            counts["product correction failed"] += 1
        if _ck_row_step_done(
            row, "ck9_outcome", status_key="Admin_Status", ran_key="Admin_Ran"
        ):
            counts["admin coverage updated"] += 1
        elif _ck_row_step_failed(
            row, "ck9_outcome", status_key="Admin_Status", ran_key="Admin_Ran"
        ):
            counts["admin coverage failed"] += 1
        if _ck_row_step_done(
            row, "ck5_outcome", status_key="Schedule_Status", ran_key="Schedule_Ran"
        ):
            counts["finance payments scheduled"] += 1
        elif _ck_row_step_failed(
            row, "ck5_outcome", status_key="Schedule_Status", ran_key="Schedule_Ran"
        ):
            counts["finance payments failed"] += 1

    order = (
        "finance program updated",
        "finance program failed",
        "loan IDs applied",
        "loan IDs failed",
        "unprocessed removed",
        "unprocessed remove failed",
        "monthly invoice",
        "card on file",
        "card on file failed",
        "first payment dates set",
        "first payment dates failed",
        "next payment dates set",
        "next payment dates failed",
        "PIF to financed",
        "product corrected",
        "product correction failed",
        "admin coverage updated",
        "admin coverage failed",
        "finance payments scheduled",
        "finance payments failed",
    )
    return [(label, counts[label]) for label in order if counts[label] > 0]
