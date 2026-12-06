"""Plain-language bot descriptions for fleet reports (mirrors ui/index.html PLAIN_DESC)."""

from __future__ import annotations

import re

# Keep in sync with PLAIN_DESC in command_center/ui/index.html
PLAIN_DESC_BY_BOT_ID: dict[str, str] = {
    "apply-to-privatecompany1": (
        "Posts finance payments into PrivateCompany1 CRM for each row in your file — quote ID, amount, "
        "and payment date. Runs with parallel Chrome workers and can text you when it finishes."
    ),
    "auth-cron": (
        "Runs a payment authorization for each quote in your file — charges a card or logs a paper "
        "check — then sorts results by what happened (approved, declined, skipped, and so on). "
        "You pick payment type and method before starting."
    ),
    "crmpc2-match": (
        "Opens each policy in PrivateCompany1, reads payment info on file, and tries to match the last four "
        "digits against PrivateCompany2 (6-digit loan) or PrivateCompany3 PrivateCompany5 (8-digit loan). Writes a match report CSV "
        "when done."
    ),
    "privatecompany1-apply-loan-id": (
        "Updates the Loan ID and financing status fields on PrivateCompany1 policies from a quote-and-loan-ID "
        "list. Uses multiple Chrome workers and can send a finish SMS."
    ),
    "privatecompany1-apply-pay-source": (
        "Adds or updates credit card (and ACH when your file includes those columns) payment methods "
        "on PrivateCompany1 financing for each quote. Leaves the existing finance payment method unchanged "
        "and logs a history note with card last-four."
    ),
    "privatecompany1-bring-inhouse": (
        "Brings policies in-house in PrivateCompany1 using your CSV — quote ID, finance account number, and "
        "first auto payment date. Runs in parallel and can notify you by SMS when complete."
    ),
    "privatecompany1-cancellation-cron": (
        "Cancels PrivateCompany1 policies from your list, using the cancel reason and notes you provide in "
        "the CSV. Parallel workers; optional Twilio text when the run finishes."
    ),
    "privatecompany1-new-sale-conversions": (
        "For duplicate-sale cleanup: cancels the old policy with a PrivateCompany9 note, then resells PrivateCompany Auto "
        "using plan, premium, and payment dates from your CSV."
    ),
    "privatecompany2-collection-cron": (
        "Submits collection payments on PrivateCompany2 loans from a loan ID and amount list. Skips escalation "
        "cases automatically and can text results when done."
    ),
    "privatecompany2-disable-autopay": (
        "Turns off autopay on PrivateCompany2 loans listed in your CSV (Store 1 and Store 2). Writes a finished "
        "results file next to your input."
    ),
    "privatecompany2-loan-mod": (
        "Applies loan-modification discounts on PrivateCompany2 as payments, using loan ID and amount from your "
        "file. Skips rows already processed today unless you unlock the override toggle."
    ),
    "privatecompany2-upload": (
        "Downloads call recordings from links in your CSV and uploads them to PrivateCompany2 as dealer recording "
        "documents. Workers share a queue so many loans can upload in parallel."
    ),
    "new-conversion-bot": (
        "Converts PrivateCompany2 policies from your CSV — Auto, Home, or Mixed rows — through the combined "
        "conversion flow. Supports manual worker count or RAM Efficiency mode; outputs Complete or "
        "Incomplete results plus a Fixes spreadsheet when needed."
    ),
    "remove-processed-payments-bot": (
        "Clark Kent — exports policy data and applies optional Run_* toggles from a Quote ID CSV or "
        "Excel workbook. Use this when you need batch policy export and configurable run steps driven "
        "by your input file."
    ),
    "remove-unprocessed-payments": (
        "Logs into PrivateCompany1, opens each policy's Payments tab, and runs Remove UnProcessed Payments with "
        "confirmation. One row per quote in your CSV; parallel Chrome workers."
    ),
    "remove-papercheck-bot": (
        "For each quote: opens the policy in PrivateCompany1, finds paper-check payments on or after the "
        "effective date, verifies they were created by Service Account, and deletes them (keeps human-created "
        "checks). Parallel workers; SMS when finished."
    ),
    "privatecompany3-policy-conversion": (
        "Moves PrivateCompany1 policies onto PrivateCompany3 financing: remittance reset, finance program and months, "
        "coverage, premium, dates, payment cleanup, and fulfillment documents recreated. Expect a "
        "PrivateCompany3 COMPLETE CSV (and Incomplete copy if any quotes were missed)."
    ),
}


def _first_sentence(manifest_description: str) -> str:
    raw = (manifest_description or "").strip()
    if not raw:
        return "No description available."
    parts = re.split(r"[.!?]", raw, maxsplit=1)
    head = (parts[0] or "").strip()
    if not head:
        return raw
    if "." in raw or "!" in raw or "?" in raw:
        return head + "."
    return head


def plain_description_for(bot_id: str, manifest_description: str = "") -> str:
    """Human-readable description for fleet email/CSV (not manifest jargon)."""
    key = (bot_id or "").strip()
    if key in PLAIN_DESC_BY_BOT_ID:
        return PLAIN_DESC_BY_BOT_ID[key]
    return _first_sentence(manifest_description)
