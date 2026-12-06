"""Flag risky rows in a NEW CONVERSION BOT Complete CSV for operator review."""

from __future__ import annotations

import argparse
import csv
import re
from collections import defaultdict
from pathlib import Path

from qol_helpers import LOAN_ID_CAPTURE_ERROR_TYPE, LOAN_ID_ERROR_TOKEN


def _normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


def audit_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return audit rows with flags for each input Complete row."""
    name_hits: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        name_hits[_normalize_name(row.get("name", ""))].append(row)

    audit: list[dict[str, str]] = []
    for row in rows:
        flags: list[str] = []
        notes = str(row.get("notes") or "")
        status = str(row.get("status") or "").upper()
        policy_type = str(row.get("policy_type") or "").lower()
        loan_id = str(row.get("loan_id") or "").strip()
        error_type = str(row.get("error_type") or "").strip()

        if loan_id == LOAN_ID_ERROR_TOKEN or error_type == LOAN_ID_CAPTURE_ERROR_TYPE:
            flags.append("loan_id_not_captured")

        if status == "SUCCESS" and policy_type == "auto":
            if "loan_match_reason: name_term_match" in notes:
                flags.append("unverified_name_term_match")
            elif "loan_match_reason: name_term_amount_match" in notes:
                flags.append("unverified_name_term_amount_match")
            if "loan_match_reason: name_term_vin_verified" in notes:
                flags.append("vin_verified_ok")
            if "loan_id from vin_detail_page" in notes:
                flags.append("vin_detail_ok")

        name = _normalize_name(row.get("name", ""))
        if name and len(name_hits[name]) > 1:
            loan_ids = {
                str(r.get("loan_id") or "").strip()
                for r in name_hits[name]
                if str(r.get("loan_id") or "").strip()
                and str(r.get("loan_id") or "").strip() != LOAN_ID_ERROR_TOKEN
            }
            if len(loan_ids) > 1:
                flags.append("duplicate_name_different_loan")
            else:
                flags.append("duplicate_name_same_batch")

        audit.append(
            {
                "quote_id": row.get("quote_id", ""),
                "loan_id": row.get("loan_id", ""),
                "name": row.get("name", ""),
                "vin": row.get("vin", ""),
                "status": row.get("status", ""),
                "policy_type": row.get("policy_type", ""),
                "capture_method": _capture_method(notes),
                "flags": "; ".join(flags),
                "notes": notes,
            }
        )
    return audit


def _capture_method(notes: str) -> str:
    if "name_term_vin_verified" in notes:
        return "name_term_vin_verified"
    if "vin_detail_page" in notes:
        return "vin_detail_page"
    if "name_term_amount_match" in notes:
        return "name_term_amount_match"
    if "name_term_match" in notes:
        return "name_term_match"
    if "thank_you_page" in notes:
        return "thank_you_page"
    return ""


def write_audit_csv(audit_rows: list[dict[str, str]], out_path: Path) -> None:
    fieldnames = [
        "quote_id",
        "loan_id",
        "name",
        "vin",
        "status",
        "policy_type",
        "capture_method",
        "flags",
        "notes",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(audit_rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit NC conversion Complete CSV")
    parser.add_argument("complete_csv", type=Path, help="Path to *_Complete.csv")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output audit CSV (default: {input}_Audit.csv beside input)",
    )
    args = parser.parse_args()
    complete_path = args.complete_csv.resolve()
    if not complete_path.is_file():
        raise SystemExit(f"File not found: {complete_path}")

    with complete_path.open(newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))

    audit = audit_rows(rows)
    out_path = args.output or complete_path.with_name(
        complete_path.stem + "_Audit.csv"
    )
    write_audit_csv(audit, out_path)

    flagged = [r for r in audit if r.get("flags")]
    risky = [
        r
        for r in audit
        if "unverified_name_term_match" in r.get("flags", "")
        or "unverified_name_term_amount_match" in r.get("flags", "")
    ]
    print(f"Wrote {out_path}")
    print(f"Total rows: {len(audit)}")
    print(f"Flagged rows: {len(flagged)}")
    print(f"Unverified name/term Auto SUCCESS: {len(risky)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
