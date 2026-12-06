"""Post-run: end-of-run loan ID sweep (QoL-N43) on rows that converted but missed capture.

Uses search-first loans-list capture (QoL-N11), Home strict accept, and extended Auto scan.
Updates the run Complete CSV in place — not a conversion re-run.
"""

from __future__ import annotations

import argparse
import csv
import sys
from configparser import ConfigParser
from pathlib import Path
from typing import Callable

SOURCE = Path(__file__).resolve().parent
BOT = SOURCE.parent
HUB = BOT.parent.parent
sys.path.insert(0, str(HUB))
sys.path.insert(0, str(SOURCE))

from conversion_runner import RESULT_FIELDNAMES, _attach_fix_action  # noqa: E402
from privatecompany2_combined_conversion import (  # noqa: E402
    PrivateCompany2Bot,
    capture_loan_id_post_run,
    find_config_path,
    resolve_dealer_slug,
    resolve_row_mode,
)
from qol_helpers import LOAN_ID_CAPTURE_ERROR_TYPE, LOAN_ID_ERROR_TOKEN, LoanIdClaimTracker  # noqa: E402

_CONVERSION_NOTE_SIGNALS = (
    "thank_you",
    "finalize",
    "payment",
    "card added",
    "producer code",
    "loan_match",
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "utf-8"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return [{k: ("" if v is None else str(v)) for k, v in row.items()} for row in csv.DictReader(text.splitlines())]


def _write_complete(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(RESULT_FIELDNAMES), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in RESULT_FIELDNAMES})


def _index_input(path: Path) -> dict[str, dict[str, str]]:
    index: dict[str, dict[str, str]] = {}
    for row in _read_csv(path):
        qid = str(row.get("Quote ID") or row.get("quote_id") or "").strip()
        if qid:
            index[qid] = row
    return index


def _resolve_input_path(complete_path: Path, explicit: Path | None) -> Path | None:
    if explicit is not None and explicit.is_file():
        return explicit
    sibling = complete_path.parent / "input_snapshot.csv"
    return sibling if sibling.is_file() else None


def run_loan_watermark(rows: list[dict[str, str]]) -> str:
    nums: list[int] = []
    for row in rows:
        lid = str(row.get("loan_id") or "").strip()
        if lid.isdigit():
            nums.append(int(lid))
    if not nums:
        return ""
    return str(min(nums) - 1)


def needs_post_run_loan_search(row: dict[str, str]) -> bool:
    """Rows eligible for the end-of-run PrivateCompany2 loan ID sweep."""
    lid = str(row.get("loan_id") or "").strip()
    if lid and lid != LOAN_ID_ERROR_TOKEN:
        return False
    status = str(row.get("status") or "").upper()
    payment_stage = str(row.get("payment_stage") or "").strip().lower()
    error_type = str(row.get("error_type") or "").strip()

    if status == "FAIL":
        return payment_stage == "verified"

    if status not in ("SUCCESS", "INCOMPLETE"):
        return False

    if payment_stage == "verified":
        return True
    if error_type == LOAN_ID_CAPTURE_ERROR_TYPE or lid == LOAN_ID_ERROR_TOKEN:
        return True
    notes = str(row.get("notes") or "").lower()
    if any(sig in notes for sig in _CONVERSION_NOTE_SIGNALS):
        return True
    if status == "INCOMPLETE":
        return True
    return False


def needs_verified_loan_backfill(row: dict[str, str]) -> bool:
    """Alias for callers that predate QoL-N43 naming."""
    return needs_post_run_loan_search(row)


def count_missing_loan_ids(rows: list[dict[str, str]]) -> int:
    n = 0
    for row in rows:
        lid = str(row.get("loan_id") or "").strip()
        if not lid or lid == LOAN_ID_ERROR_TOKEN:
            n += 1
    return n


def _append_note(notes: str, fragment: str) -> str:
    base = str(notes or "").strip()
    return f"{base}; {fragment}" if base else fragment


def _apply_backfill(row: dict[str, str], account: str, capture_note: str) -> None:
    row["loan_id"] = account
    row["notes"] = _append_note(
        str(row.get("notes") or ""),
        f"post-run loan backfill ({capture_note[:120]})",
    )
    if str(row.get("status") or "").upper() == "FAIL" and str(row.get("error_type") or "") == "payment_not_verified":
        row["status"] = "SUCCESS"
        row["error_type"] = ""
        row["error_message"] = ""
        row["primary_failure"] = ""
    if str(row.get("error_type") or "") == LOAN_ID_CAPTURE_ERROR_TYPE and account:
        row["error_type"] = ""
        row["error_message"] = ""
        if str(row.get("status") or "").upper() == "INCOMPLETE":
            row["status"] = "SUCCESS"
    _attach_fix_action(row)


def recover_verified_loan_ids_post_run(
    complete_path: Path,
    *,
    input_path: Path | None,
    email: str,
    password: str,
    privatecompany2_store: str = "",
    headless: bool = True,
    log: Callable[[str], None] | None = None,
) -> dict[str, int]:
    """Login once, sweep missing loan IDs, rewrite Complete CSV."""
    emit = log or (lambda _m: None)
    complete_path = complete_path.resolve()
    if not complete_path.is_file():
        return {"targets": 0, "found": 0, "not_found": 0, "skipped": 0}

    input_csv = _resolve_input_path(complete_path, input_path)
    if input_csv is None:
        emit("End-of-run loan ID sweep skipped — no input CSV (snapshot or original path).")
        return {"targets": 0, "found": 0, "not_found": 0, "skipped": 0}

    rows = _read_csv(complete_path)
    input_index = _index_input(input_csv)
    targets = [r for r in rows if needs_post_run_loan_search(r)]
    stats = {
        "targets": len(targets),
        "found": 0,
        "not_found": 0,
        "skipped_no_input": 0,
        "missing_after": 0,
    }
    if not targets:
        emit("End-of-run loan ID sweep: 0 target row(s).")
        stats["missing_after"] = count_missing_loan_ids(rows)
        return stats

    watermark = run_loan_watermark(rows)
    slug = resolve_dealer_slug(privatecompany2_store)
    claimed = LoanIdClaimTracker()
    for row in rows:
        lid = str(row.get("loan_id") or "").strip()
        if lid.isdigit():
            claimed.claim(lid)

    emit("=" * 60)
    emit(
        f"End-of-run loan ID sweep: {len(targets)} target(s) "
        f"(Store {privatecompany2_store or 'default'}, watermark={watermark or 'none'})"
    )
    emit("=" * 60)

    bot = PrivateCompany2Bot(emit, headless=headless, mode="auto", low_resource=False, privatecompany2_store=privatecompany2_store)
    bot.loan_id_claims = claimed
    try:
        bot.sign_in(email, password)
        for idx, row in enumerate(targets, start=1):
            qid = str(row.get("quote_id") or "").strip()
            name = str(row.get("name") or "").strip()
            csv_row = input_index.get(qid)
            if not csv_row:
                stats["skipped_no_input"] += 1
                emit(f"  [{idx}/{len(targets)}] {qid} {name} — skip (no input row)")
                continue
            row_mode = str(row.get("policy_type") or "").strip().lower() or resolve_row_mode(csv_row)
            acct, note, _list_rows, _pages = capture_loan_id_post_run(
                bot.driver,
                csv_row,
                row_mode,
                log=emit,
                dealer_slug=slug,
                loan_id_watermark=watermark,
                claimed_ids=claimed,
            )
            if acct:
                if not claimed.try_claim(acct):
                    emit(f"  [{idx}/{len(targets)}] {qid} {name} — duplicate loan {acct}, skip")
                    acct = ""
                else:
                    _apply_backfill(row, acct, note or "loans_list")
                    stats["found"] += 1
                    emit(f"  [{idx}/{len(targets)}] {qid} {name} → loan {acct}")
            if not acct:
                stats["not_found"] += 1
                emit(f"  [{idx}/{len(targets)}] {qid} {name} — not found ({note[:100] if note else 'no match'})")
    finally:
        try:
            bot.close()
        except Exception:
            pass

    if stats["found"]:
        _write_complete(complete_path, rows)
    stats["missing_after"] = count_missing_loan_ids(rows)
    emit(
        f"End-of-run loan ID sweep: recovered {stats['found']} of {stats['targets']} "
        f"({stats['missing_after']} still missing on Complete)"
    )
    return stats


def _load_creds(config_path: Path | None) -> tuple[str, str]:
    path = config_path
    if path is None:
        found = find_config_path()
        path = Path(found) if found else SOURCE / "config.txt"
    if not path.is_file():
        raise FileNotFoundError(f"config.txt not found: {path}")
    cfg = ConfigParser()
    cfg.read(path, encoding="utf-8")
    email = cfg.get("CREDENTIALS", "email", fallback="").strip()
    password = cfg.get("CREDENTIALS", "password", fallback="").strip()
    if not email or not password:
        raise ValueError(f"{path} must have [CREDENTIALS] email and password")
    return email, password


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("complete_csv", type=Path, help="Path to *_Complete.csv")
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Original input CSV (default: input_snapshot beside Complete)",
    )
    parser.add_argument("--store", type=str, default="", help="PrivateCompany2 store slug override")
    parser.add_argument("--headed", action="store_true", help="Run Chrome headed")
    args = parser.parse_args()
    email, password = _load_creds(None)
    stats = recover_verified_loan_ids_post_run(
        args.complete_csv,
        input_path=args.input,
        email=email,
        password=password,
        privatecompany2_store=args.store,
        headless=not args.headed,
        log=print,
    )
    print(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
