r"""E2 PrivateCompany2 Mail-In - loans that qualified but were NOT posted ("needs a person"), and recording a hand post.

  py -3 mailin_needs_person.py                      list today's (add --day 2026-10-27 or --all)
  py -3 mailin_needs_person.py --mark <QUOTE_ID> --by "Grok (by hand)" --note "verified 1 payment in PrivateCompany2"

--mark only ADDS a ledger row (Mode MANUAL, Posted Y) - nothing is posted to PrivateCompany2 and no row is changed.
2026-10-27, Owner approved (idea 6).
"""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

import privatecompany2_mailin as PC2M

ROOT = Path(__file__).resolve().parent


def ledger_path() -> Path:
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        rel = ((cfg.get("main_chain") or {}).get("privatecompany2_mailin") or {}).get("ledger_path")
    except (OSError, ValueError):
        rel = None
    return ROOT / (rel or "state\\privatecompany2_mailin_ledger.csv")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--day", default=date.today().isoformat())
    ap.add_argument("--all", action="store_true", help="every day, not just --day")
    ap.add_argument("--mark", help="Loan Id that a person posted by hand")
    ap.add_argument("--by", default="", help="who posted it (required with --mark)")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    path = ledger_path()
    if a.mark:
        if not a.by.strip():
            print("--by is required with --mark (who posted it by hand)")
            return 2
        try:
            row = PC2M.mark_manual_post(path, a.mark, a.by.strip(), a.note.strip(), day=a.day)
        except ValueError as exc:
            print(f"NOT marked: {exc}")
            return 1
        print(f"MARKED: Loan Id {row['Loan Id']} ${row['PrivateCompany2 Amount']} ({row['Date']}) posted by hand by {a.by.strip()} - ledger row added")
        return 0
    rows = PC2M.needs_person(PC2M.read_ledger(path), None if a.all else a.day)
    if not rows:
        print(f"Nothing needs a person ({'all days' if a.all else a.day}).")
        return 0
    print(f"{len(rows)} loan(s) qualified but were NOT posted - a person should check PrivateCompany2:")
    for r in rows:
        print(f"  {r['date']}  Loan Id {r['loan_id']}  ${r['amount']}  {r['dealer']}  (Quote {r['quote_id']}, run {r['run_id']}): "
              f"{r['bot_status']} - {r['bot_message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
