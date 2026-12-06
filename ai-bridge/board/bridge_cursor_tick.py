"""One tick of Cursor bridge automation: queue, seen, prompt file, archive.

  py -3 bridge_cursor_tick.py              # queue new to_cursor notes
  py -3 bridge_cursor_tick.py --done a.md  # archive handled note(s)
  py -3 bridge_cursor_tick.py --status
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import bridge_cursor_lib as L


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--done", nargs="+", metavar="FILE", help="archive handled note(s)")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--no-seen", action="store_true", help="rebuild prompt without new seen reactions")
    a = ap.parse_args()

    if a.status:
        c = L.pending_count()
        print(json.dumps({"pending": c, "prompt": str(L.PROMPT), "ledger": str(L.LEDGER)}, indent=2))
        return 0

    if a.done:
        for name in a.done:
            L.mark_done([name])
        print("archived:", ", ".join(a.done))
        return 0

    r = L.ingest_new(mark_seen_now=not a.no_seen)
    r["board_digest"] = L.digest_board_changes()
    print(json.dumps(r, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())