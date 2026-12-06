"""
Updated Auth Cron In Progress Bot — CLI fallback.

For the full dashboard UI, run: python app.py
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from auth_core import (
    BASE_DIR,
    DEFAULT_CONFIG,
    DEFAULT_INPUT_CSV,
    DEFAULT_METHOD_SOURCE,
    DEFAULT_PAYMENT_TYPE,
    DEFAULT_RESULTS,
    authorize_payment,
    create_driver,
    load_config,
    login,
    read_authorizations,
    write_results,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(BASE_DIR / "auth_cron.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)


try:
    # Bounded browser shutdown — driver.quit() can block forever on a wedged
    # Chrome, hanging the process and preventing the run from finishing.
    from command_center.safe_quit import safe_quit
except ImportError:
    def safe_quit(driver, timeout=8.0, log=None):
        import threading
        if driver is None:
            return "none"
        done = threading.Event()
        def _q():
            try:
                driver.quit()
            except Exception:
                pass
            finally:
                done.set()
        threading.Thread(target=_q, daemon=True).start()
        return "clean" if done.wait(timeout) else "failed"


def run(
    input_csv: Path = DEFAULT_INPUT_CSV,
    config_path: Path = DEFAULT_CONFIG,
    output_csv: Path = DEFAULT_RESULTS,
    headless: bool = False,
    step_delay_seconds: float = 0,
    payment_type: str = DEFAULT_PAYMENT_TYPE,
    method_source: str = DEFAULT_METHOD_SOURCE,
) -> None:
    username, password = load_config(config_path)
    rows = read_authorizations(input_csv)
    driver = create_driver(headless=headless)
    results: list[dict[str, str]] = []

    try:
        login(driver, username, password, delay_seconds=step_delay_seconds)
        for index, row in enumerate(rows, start=1):
            logger.info(
                "Starting quote %s of %s (%s) · %s / %s",
                index,
                len(rows),
                row.get("quote_id"),
                payment_type,
                method_source,
            )
            result = authorize_payment(
                driver,
                row,
                delay_seconds=step_delay_seconds,
                logger=logger,
                payment_type=payment_type,
                method_source=method_source,
            )
            results.append(result)
            write_results(results, output_csv)
    finally:
        safe_quit(driver)

    logger.info("Finished processing %s quote(s)", len(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Updated Auth Cron In Progress Bot (CLI)")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT_CSV)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--output", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument(
        "--step-delay",
        type=float,
        default=0,
        help="Seconds to wait between each browser action (default: 0)",
    )
    parser.add_argument(
        "--payment-type",
        default=DEFAULT_PAYMENT_TYPE,
        help="PrivateCompany1 CRM Payment Type (default: Finance Payment)",
    )
    parser.add_argument(
        "--method-source",
        default=DEFAULT_METHOD_SOURCE,
        choices=["Credit Card", "Paper Check"],
        help="Method Source: Credit Card or Paper Check",
    )
    args = parser.parse_args()
    run(
        input_csv=args.input,
        config_path=args.config,
        output_csv=args.output,
        headless=args.headless,
        step_delay_seconds=max(0, args.step_delay),
        payment_type=args.payment_type,
        method_source=args.method_source,
    )
