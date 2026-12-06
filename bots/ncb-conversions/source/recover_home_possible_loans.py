"""Backfill Possible loan: N onto Home LOAN_ID_ERROR rows (Fixes/notes only).

Not a conversion re-run. Never changes loan_id — stays LOAN_ID_ERROR.

Reuses find_home_possible_loan_id: name, email, policy/address, pricing, then
Products-tab coverage (QoL-N24) when the tooltip is visible. LoanIdClaimTracker
so one Account # is never suggested twice.

Example:
  python recover_home_possible_loans.py path/to/privatecompany2_run_....csv
  python recover_home_possible_loans.py path/to/foo_Complete.csv --input path/to/input_snapshot.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
from configparser import ConfigParser
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
BOT = SOURCE.parent
HUB = BOT.parent.parent
sys.path.insert(0, str(HUB))
sys.path.insert(0, str(SOURCE))

from conversion_runner import RESULT_FIELDNAMES, _attach_fix_action  # noqa: E402
from privatecompany2_combined_conversion import (  # noqa: E402
    PrivateCompany2Bot,
    collect_loans_list_rows,
    dealer_loans_list_url,
    filter_loan_rows_by_term_type,
    find_config_path,
    find_home_possible_loan_id,
    resolve_dealer_slug,
    _pause,
)
from qol_helpers import (  # noqa: E402
    LOAN_ID_CAPTURE_ERROR_TYPE,
    LOAN_ID_ERROR_TOKEN,
    LoanIdClaimTracker,
    parse_possible_loan_id_from_notes,
    publish_fixes_workbook,
    resolve_loan_id_capture_fix_action_from_row,
)


def _log(msg: str) -> None:
    print(msg, flush=True)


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


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return [{k: ("" if v is None else str(v)) for k, v in row.items()} for row in csv.DictReader(handle)]


def _write_complete(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = list(RESULT_FIELDNAMES)
    # Preserve any extra keys already present, but never drop the frozen 17.
    extras: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames and key not in extras:
                extras.append(key)
    # Frozen schema: write only RESULT_FIELDNAMES
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def _index_input(path: Path) -> dict[str, dict[str, str]]:
    index: dict[str, dict[str, str]] = {}
    for row in _read_csv(path):
        qid = str(row.get("Quote ID") or row.get("quote_id") or "").strip()
        if qid:
            index[qid] = row
    return index


def _resolve_input_path(complete_path: Path, explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_file():
            raise FileNotFoundError(f"input CSV not found: {explicit}")
        return explicit
    sibling = complete_path.parent / "input_snapshot.csv"
    if sibling.is_file():
        return sibling
    raise FileNotFoundError(
        f"No input snapshot next to {complete_path.name}; pass --input path/to/input.csv"
    )


def _is_home_loan_id_miss(row: dict) -> bool:
    if str(row.get("loan_id") or "").strip() != LOAN_ID_ERROR_TOKEN:
        return False
    ptype = str(row.get("policy_type") or "").strip().lower()
    return ptype == "home"


def _append_possible_note(notes: str, account: str) -> str:
    frag = f"possible_loan_id: {account}"
    base = str(notes or "").strip()
    if "possible_loan_id:" in base.lower():
        # Replace prior possible with the new verified one
        parts = [p.strip() for p in base.split(";") if p.strip()]
        parts = [p for p in parts if not p.lower().startswith("possible_loan_id:")]
        parts.append(frag)
        return "; ".join(parts)
    return f"{base}; {frag}" if base else frag


def recover(
    complete_path: Path,
    *,
    input_path: Path | None = None,
    config_path: Path | None = None,
    headless: bool = False,
    limit: int | None = None,
    privatecompany2_store: str = "",
) -> dict[str, int]:
    complete_path = complete_path.resolve()
    if not complete_path.is_file():
        raise FileNotFoundError(complete_path)

    input_csv = _resolve_input_path(complete_path, input_path)
    rows = _read_csv(complete_path)
    input_index = _index_input(input_csv)
    email, password = _load_creds(config_path)

    claimed = LoanIdClaimTracker()
    for row in rows:
        lid = str(row.get("loan_id") or "").strip()
        if lid and lid != LOAN_ID_ERROR_TOKEN and lid.isdigit():
            claimed.claim(lid)

    targets = [r for r in rows if _is_home_loan_id_miss(r)]
    if limit is not None:
        targets = targets[: max(0, int(limit))]

    stats = {
        "targets": len(targets),
        "found": 0,
        "not_found": 0,
        "skipped_has_possible": 0,
        "skipped_no_input": 0,
        "skipped_no_tokens": 0,
    }

    if not targets:
        _log("No Home LOAN_ID_ERROR rows to recover.")
        return stats

    _log(f"Recovering possible loans for {len(targets)} Home LOAN_ID_ERROR row(s)…")
    _log("Not a conversion re-run — loan_id stays LOAN_ID_ERROR; Fixes/notes only.")
    _log(
        "Strict verify: name, email, policy/address, pricing, then Products-tab coverage."
    )
    _log(f"Complete: {complete_path}")
    _log(f"Input:    {input_csv}")

    slug = resolve_dealer_slug(privatecompany2_store)
    loans_url = dealer_loans_list_url(slug)
    bot = PrivateCompany2Bot(
        _log,
        headless=headless,
        mode="home",
        low_resource=False,
        privatecompany2_store=str(privatecompany2_store or "").strip(),
    )
    bot.loan_id_claims = claimed
    try:
        bot.sign_in(email, password)
        _log(f"Loading loans list ({loans_url})…")
        bot.driver.get(loans_url)
        _pause(1.5)
        list_rows, pages = collect_loans_list_rows(bot.driver, log=_log)
        _log(f"Loans list: {len(list_rows)} rows across {pages} page(s)")

        # Refresh list periodically so new pages stay current between detail hops
        for idx, row in enumerate(targets, start=1):
            qid = str(row.get("quote_id") or "").strip()
            name = str(row.get("name") or "").strip()
            notes = str(row.get("notes") or "")
            existing_possible = parse_possible_loan_id_from_notes(notes)
            if existing_possible:
                _log(f"[{idx}/{len(targets)}] {qid} {name} — skip (already possible_loan_id: {existing_possible})")
                claimed.claim(existing_possible)
                stats["skipped_has_possible"] += 1
                continue

            csv_row = input_index.get(qid)
            if not csv_row:
                _log(f"[{idx}/{len(targets)}] {qid} {name} — skip (no input row)")
                stats["skipped_no_input"] += 1
                continue

            candidates = filter_loan_rows_by_term_type(csv_row, list_rows, "home")
            if not candidates:
                # Refresh full list once if empty candidate set
                bot.driver.get(loans_url)
                _pause(1.0)
                list_rows, pages = collect_loans_list_rows(bot.driver, log=_log)
                candidates = filter_loan_rows_by_term_type(csv_row, list_rows, "home")

            if not candidates:
                _log(f"[{idx}/{len(targets)}] {qid} {name} — no HW+term candidates on list")
                stats["not_found"] += 1
                continue

            possible, frag = find_home_possible_loan_id(
                bot.driver,
                csv_row,
                candidates,
                log=_log,
                claimed_ids=claimed,
            )
            if not possible:
                _log(f"[{idx}/{len(targets)}] {qid} {name} — no strict match")
                stats["not_found"] += 1
                # Return to list for next row
                try:
                    bot.driver.get(loans_url)
                    _pause(0.8)
                except Exception:
                    pass
                continue

            row["notes"] = _append_possible_note(notes, possible)
            if not str(row.get("error_type") or "").strip():
                row["error_type"] = LOAN_ID_CAPTURE_ERROR_TYPE
            row["fix_action"] = resolve_loan_id_capture_fix_action_from_row(row)
            row["rerun_eligible"] = "no"
            # loan_id must remain LOAN_ID_ERROR
            row["loan_id"] = LOAN_ID_ERROR_TOKEN
            _attach_fix_action(row)
            stats["found"] += 1
            _log(
                f"[{idx}/{len(targets)}] {qid} {name} — Possible loan: {possible} "
                f"(loan_id stays {LOAN_ID_ERROR_TOKEN})"
            )
            try:
                bot.driver.get(loans_url)
                _pause(0.8)
            except Exception:
                pass
    finally:
        try:
            bot.close()
        except Exception:
            pass

    # Refresh fix_action on all loan-id alert rows after notes updates
    for row in rows:
        if str(row.get("loan_id") or "").strip() == LOAN_ID_ERROR_TOKEN:
            row["error_type"] = row.get("error_type") or LOAN_ID_CAPTURE_ERROR_TYPE
            _attach_fix_action(row)

    _write_complete(complete_path, rows)
    _log(f"Wrote Complete: {complete_path}")

    # Prefer publishing Fixes next to the Complete stem (or input stem if Complete is privatecompany2_run_*)
    publish_input = input_csv
    dest_fixes = complete_path.with_name(f"{complete_path.stem}_Fixes.xlsx")
    fixes = publish_fixes_workbook(
        publish_input,
        complete_path,
        auto_open=False,
        dest_path=dest_fixes,
        input_csv_path=input_csv,
        include_rerun_input=False,
    )
    if fixes:
        _log(f"Fixes workbook: {fixes}")
    else:
        _log("Fixes workbook not written (no alert/agent rows or openpyxl missing)")

    _log(
        "Summary: "
        f"targets={stats['targets']} found={stats['found']} "
        f"not_found={stats['not_found']} "
        f"skipped_has_possible={stats['skipped_has_possible']} "
        f"skipped_no_input={stats['skipped_no_input']}"
    )
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "After a conversion run: backfill Possible loan IDs onto Home "
            "LOAN_ID_ERROR Complete rows (Fixes/notes only; not a re-run). "
            "Strict verify includes Products-tab coverage when visible."
        )
    )
    parser.add_argument(
        "complete_csv",
        type=Path,
        help="Path to Complete or privatecompany2_run_*.csv with LOAN_ID_ERROR Home rows",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        help="Input/snapshot CSV (default: input_snapshot.csv beside Complete)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to config.txt with [CREDENTIALS] (default: bot find_config_path)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chrome headless (default: headed / visible)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only process the first N Home LOAN_ID_ERROR rows (smoke)",
    )
    parser.add_argument(
        "--store",
        type=str,
        default="",
        help="PrivateCompany2 store 2 or 3 (default: PRIVATECOMPANY2_STORE env / Store 2)",
    )
    args = parser.parse_args(argv)
    try:
        recover(
            args.complete_csv,
            input_path=args.input,
            config_path=args.config,
            headless=bool(args.headless),
            limit=args.limit,
            privatecompany2_store=args.store,
        )
    except Exception as exc:
        _log(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
