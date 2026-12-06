#!/usr/bin/env python3
"""PC2 Sheet Refresh Bot - standalone CLI."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from source import runlock
from source.config import get_int, load_config
from source.logging_util import setup_logger
from source.pipeline import (
    MODES, FULL_STEPS, ExcelCrashedError, WorkbookInUseError, run_pipeline, run_downloads,
)

# Exit codes: 0 PASS | 1 FAIL | 3 already running | 4 workbook in use (skipped) | 70/71/72 Excel crashed in final save


def main() -> int:
    p = argparse.ArgumentParser(
        description=(
            "Refresh Test PC2 Desktop sheets "
            "(BOB / PrivateCompany3 / Inception / PC2 Trans / PrivateCompany8 / PC2 Schedule / formula sync). "
            "Full mode: downloads, pastes, then one final Save (no mid-sheet Saves)."
        )
    )
    p.add_argument("--mode", choices=MODES, default=None, help="full or one sheet/sync (default: config)")
    p.add_argument("--paste-only", action="store_true", help="Skip downloads; use newest files in Downloads")
    p.add_argument("--config", type=Path, default=None, help="Path to config.ini")
    p.add_argument(
        "--download-only",
        nargs="?",
        const="privatecompany3,inception,privatecompany8,ita",
        default=None,
        metavar="KINDS",
        help="Only run the browser downloads + sanity guards (no Excel, no paste, no Save). "
        "KINDS = comma list of privatecompany3,inception,privatecompany8,ita,tagged,privatecompany4 (default all)",
    )
    p.add_argument("--scheduled", action="store_true",
                   help="Task Scheduler pass: Inception Transaction Auth runs only on the first successful pass of the day")
    p.add_argument("--headed", action="store_true", help="Show the separate bot browser window (default headless)")
    p.add_argument("--skip-privatecompany3", action="store_true",
                   help="Full mode only: do NOT download / paste the PrivateCompany5 PrivateCompany3 export (PrivateCompany3BOB is left exactly as it is). "
                        "For when PrivateCompany3BOB was already updated today (one PrivateCompany3 update a day is enough). Off by default; "
                        "the PC2 Cron Chain adds it only after proving today's PrivateCompany3BOB paste exists in a saved run.")
    args = p.parse_args()

    log = setup_logger()
    log.info("Modes: %s | Full order: %s", ", ".join(MODES), " -> ".join(FULL_STEPS))
    try:
        stale_h = get_int(load_config(args.config), "run", "lock_stale_hours", 2)
    except Exception:  # noqa: BLE001
        stale_h = 2
    try:
        runlock.acquire(stale_hours=stale_h, what="download-only" if args.download_only else (args.mode or "full"))
    except runlock.AlreadyRunning as exc:
        log.error("PC2 Sheet Refresh Bot is %s", exc)
        print(f"\n*** PC2 Sheet Refresh Bot is {exc} ***")
        return 3
    try:
        return _run(args, log)
    finally:
        runlock.release()


def _run(args, log) -> int:
    if args.download_only:
        kinds = [k.strip().lower() for k in args.download_only.split(",") if k.strip()]
        try:
            for r in run_downloads(kinds, config_path=args.config, headed=args.headed):
                log.info("OK %s", {k: v for k, v in r.items() if k not in ("link",)})
            log.info("Download-only done (%s download(s)); workbook not touched", len(kinds))
            return 0
        except Exception as exc:  # noqa: BLE001
            log.exception("FAILED: %s", exc)
            return 1
    if args.headed:
        log.info("--headed: separate bot browser will be visible")
    try:
        results = run_pipeline(
            mode=args.mode, paste_only=args.paste_only or None, config_path=args.config, headed=args.headed,
            scheduled=args.scheduled, skip_privatecompany3=args.skip_privatecompany3,
        )
        for r in results:
            log.info("OK %s", r)
        log.info("All done (%s step(s))", len(results))
        return 0
    except ExcelCrashedError as exc:
        bar = "*" * 78
        log.error(bar)
        log.error("*** %s", exc)
        if exc.safety_copy:
            log.error("*** The refreshed workbook is safe at: %s", exc.safety_copy)
        log.error("*** Excel crashed; the OneDrive workbook was NOT updated by this run (exit %s). "
                  "Do NOT Quit Excel; reopen Test PC2 and rerun.", exc.exit_code)
        log.error(bar)
        return exc.exit_code
    except WorkbookInUseError as exc:
        log.error("*** SKIPPED: %s", exc)
        return 4
    except Exception as exc:  # noqa: BLE001
        log.exception("FAILED: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
