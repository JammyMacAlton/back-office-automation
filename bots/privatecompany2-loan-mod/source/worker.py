"""Multiprocessing worker for parallel loan modification processing."""

from __future__ import annotations

import logging
import os
import time
from multiprocessing import Queue
from pathlib import Path
from queue import Empty

import payment_core
from payment_core import (
    create_driver,
    load_config,
    load_escalation_limit,
    login,
    process_loan_modification,
    step_delay,
    write_results,
)


def scrape_worker(**kwargs):
    """Command Center trampoline — bot_runner.run_worker calls this name."""
    os.environ["BOT_PAUSE_SECONDS"] = str(float(kwargs.get("step_delay_seconds") or 0))
    allow_same_day_apply = bool(kwargs.get("allow_same_day_apply", False))
    allow_over_escalation_limit = _kw_bool(kwargs.get("allow_over_escalation_limit", False))
    ignore_same_day_declined = _kw_bool(kwargs.get("ignore_same_day_declined", False))
    job_queue = kwargs.get("job_queue")
    if job_queue is not None:
        return queue_payment_worker(
            worker_id=int(kwargs["worker_id"]),
            job_queue=job_queue,
            config_path=str(kwargs["config_path"]),
            headless=bool(kwargs.get("headless", False)),
            runs_dir=str(kwargs["runs_dir"]),
            event_queue=kwargs["event_queue"],
            stop_event=kwargs["stop_event"],
            retire_event=kwargs.get("retire_event"),
            step_delay_seconds=float(kwargs.get("step_delay_seconds") or 0),
            allow_same_day_apply=allow_same_day_apply,
            allow_over_escalation_limit=allow_over_escalation_limit,
            ignore_same_day_declined=ignore_same_day_declined,
        )
    return payment_worker(
        worker_id=int(kwargs["worker_id"]),
        payments=list(kwargs.get("payments") or []),
        config_path=str(kwargs["config_path"]),
        headless=bool(kwargs.get("headless", False)),
        runs_dir=str(kwargs["runs_dir"]),
        event_queue=kwargs["event_queue"],
        stop_event=kwargs["stop_event"],
        step_delay_seconds=float(kwargs.get("step_delay_seconds") or 0),
        allow_same_day_apply=allow_same_day_apply,
        allow_over_escalation_limit=allow_over_escalation_limit,
        ignore_same_day_declined=ignore_same_day_declined,
    )


def _kw_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _log_run_settings(
    worker_id: int,
    logger: logging.Logger,
    event_queue,
    escalation_limit,
    allow_over_escalation_limit: bool,
    allow_same_day_apply: bool,
    ignore_same_day_declined: bool = False,
) -> None:
    """Record toggle state at run start (worker log; worker 1 also posts to the Command Center log)."""
    try:
        limit_txt = f"${float(escalation_limit):,.2f}"
    except (TypeError, ValueError):
        limit_txt = str(escalation_limit)
    over_txt = (
        f"ON - amounts over {limit_txt} are applied up to the PrivateCompany2 "
        f"${payment_core.DISCOUNT_AMOUNT_LIMIT:,.2f} cap (over the cap = skipped, not submitted)"
        if allow_over_escalation_limit
        else (
            f"OFF - amounts over {limit_txt} skipped as Escalation; over "
            f"${payment_core.DISCOUNT_AMOUNT_LIMIT:,.2f} skipped (PrivateCompany2 cap)"
        )
    )
    message = (
        f"Run settings: Allow payments over {limit_txt} = {over_txt}; "
        f"Allow same-day apply = {'ON' if allow_same_day_apply else 'OFF'}; "
        f"Ignore same-day declined = {'ON' if ignore_same_day_declined else 'OFF'}"
    )
    logger.info(message)
    if worker_id == 1 and event_queue is not None:
        try:
            event_queue.put({"type": "log", "worker_id": worker_id, "message": message})
        except Exception:
            pass


def _recover_saved_unverified(
    old_driver,
    result: dict,
    payment: dict,
    username: str,
    password: str,
    headless: bool,
    step_delay_seconds: float,
    logger: logging.Logger,
):
    """After a post-Save browser failure: open a fresh bot browser and re-check (read-only).

    Never resubmits. Returns the new driver (or None if it could not be started).
    Only the bot's own Selenium driver is quit; no other Chrome is touched.
    """
    loan_id = payment.get("loan_id", "")
    amount = payment.get("amount", "")
    if old_driver is not None:
        try:
            old_driver.quit()
        except Exception:
            pass
    new_driver = None
    try:
        new_driver = create_driver(headless=headless)
        login(new_driver, username, password, delay_seconds=step_delay_seconds)
        verified, verify_msg = payment_core.verify_saved_discount(
            new_driver, loan_id, amount, step_delay_seconds
        )
    except Exception as exc:
        logger.error("Loan %s - fresh-browser re-check failed: %s", loan_id, exc)
        result["message"] = f"{result.get('message', '')} [fresh-browser re-check failed: {exc}]"
        return new_driver
    if verified:
        logger.info("Loan %s - verified after browser restart: %s", loan_id, verify_msg)
        result["status"] = "success"
        result["message"] = f"Verified after browser restart: {verify_msg}"
    else:
        logger.warning("Loan %s - still not verified after browser restart: %s", loan_id, verify_msg)
        result["message"] = f"{result.get('message', '')} [fresh-browser re-check: {verify_msg}]"
    return new_driver


def _setup_worker_logger(worker_id: int, runs_dir: Path) -> logging.Logger:
    runs_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    handler = logging.FileHandler(runs_dir / f"worker_{worker_id}.log", encoding="utf-8")
    handler.setFormatter(formatter)

    logger = logging.getLogger(f"worker.{worker_id}")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.propagate = False

    core_logger = logging.getLogger("payment_core")
    core_logger.setLevel(logging.INFO)
    core_logger.handlers.clear()
    core_logger.addHandler(handler)
    core_logger.propagate = False

    return logger


def _process_one(
    driver,
    payment: dict,
    worker_id: int,
    logger: logging.Logger,
    step_delay_seconds: float,
    escalation_limit,
    allow_same_day_apply: bool = False,
    allow_over_escalation_limit: bool = False,
    ignore_same_day_declined: bool = False,
) -> dict:
    step_delay(step_delay_seconds)
    try:
        result = process_loan_modification(
            driver,
            payment.get("loan_id", ""),
            payment.get("amount", ""),
            logger=logger,
            delay_seconds=step_delay_seconds,
            escalation_limit=escalation_limit,
            allow_same_day_apply=allow_same_day_apply,
            allow_over_escalation_limit=allow_over_escalation_limit,
            privatecompany2_store=payment.get("privatecompany2_store"),
            dealer=payment.get("dealer"),
            ignore_same_day_declined=ignore_same_day_declined,
        )
    except Exception as exc:
        result = {
            "loan_id": payment.get("loan_id", ""),
            "amount": payment.get("amount", ""),
            "dealer": payment.get("dealer", ""),
            "status": "error",
            "message": f"Error: {exc}",
            "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        logger.exception("Loan %s failed: %s", payment.get("loan_id"), exc)
    result["worker_id"] = worker_id
    return result


def payment_worker(
    worker_id: int,
    payments: list[dict[str, str]],
    config_path: str,
    headless: bool,
    runs_dir: str,
    event_queue: Queue,
    stop_event,
    step_delay_seconds: float = 0,
    allow_same_day_apply: bool = False,
    allow_over_escalation_limit: bool = False,
    ignore_same_day_declined: bool = False,
) -> None:
    runs_path = Path(runs_dir)
    logger = _setup_worker_logger(worker_id, runs_path)
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"

    event_queue.put(
        {
            "type": "worker_started",
            "worker_id": worker_id,
            "total": len(payments),
        }
    )

    driver = None
    try:
        username, password = load_config(Path(config_path))
        escalation_limit = load_escalation_limit(Path(config_path))
        _log_run_settings(
            worker_id,
            logger,
            event_queue,
            escalation_limit,
            allow_over_escalation_limit,
            allow_same_day_apply,
            ignore_same_day_declined,
        )
        if stop_event.is_set():
            event_queue.put(
                {
                    "type": "worker_stopped",
                    "worker_id": worker_id,
                    "processed": 0,
                }
            )
            return

        driver = create_driver(headless=headless)
        login(driver, username, password, delay_seconds=step_delay_seconds)

        for index, payment in enumerate(payments, start=1):
            if stop_event.is_set():
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": index - 1,
                    }
                )
                break

            result = _process_one(
                driver,
                payment,
                worker_id,
                logger,
                step_delay_seconds,
                escalation_limit,
                allow_same_day_apply=allow_same_day_apply,
                allow_over_escalation_limit=allow_over_escalation_limit,
                ignore_same_day_declined=ignore_same_day_declined,
            )
            if result.get("status") == "needs_review":
                driver = _recover_saved_unverified(
                    driver,
                    result,
                    payment,
                    username,
                    password,
                    headless,
                    step_delay_seconds,
                    logger,
                )
            results.append(result)
            write_results(results, output_csv)
            event_queue.put(
                {
                    "type": "result",
                    "worker_id": worker_id,
                    "index": index,
                    "total": len(payments),
                    "result": result,
                }
            )
        else:
            event_queue.put(
                {
                    "type": "worker_done",
                    "worker_id": worker_id,
                    "processed": len(payments),
                }
            )
    except Exception as exc:
        logger.exception("Worker %s failed: %s", worker_id, exc)
        event_queue.put(
            {
                "type": "worker_error",
                "worker_id": worker_id,
                "error": str(exc),
            }
        )
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        time.sleep(0.2)


def queue_payment_worker(
    worker_id: int,
    job_queue: Queue,
    config_path: str,
    headless: bool,
    runs_dir: str,
    event_queue: Queue,
    stop_event,
    retire_event=None,
    step_delay_seconds: float = 0,
    allow_same_day_apply: bool = False,
    allow_over_escalation_limit: bool = False,
    ignore_same_day_declined: bool = False,
) -> None:
    """Pull loans from a shared queue until empty, stopped, or retired (RAM Efficiency)."""
    runs_path = Path(runs_dir)
    logger = _setup_worker_logger(worker_id, runs_path)
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"
    processed_count = 0

    event_queue.put(
        {
            "type": "worker_started",
            "worker_id": worker_id,
            "total": 0,
            "mode": "queue",
        }
    )

    driver = None
    try:
        username, password = load_config(Path(config_path))
        escalation_limit = load_escalation_limit(Path(config_path))
        _log_run_settings(
            worker_id,
            logger,
            event_queue,
            escalation_limit,
            allow_over_escalation_limit,
            allow_same_day_apply,
            ignore_same_day_declined,
        )
        if stop_event.is_set() or (retire_event is not None and retire_event.is_set()):
            event_queue.put(
                {
                    "type": "worker_stopped",
                    "worker_id": worker_id,
                    "processed": 0,
                }
            )
            return

        driver = create_driver(headless=headless)
        login(driver, username, password, delay_seconds=step_delay_seconds)

        while True:
            if stop_event.is_set():
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": processed_count,
                    }
                )
                break
            if retire_event is not None and retire_event.is_set():
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": processed_count,
                        "retired": True,
                    }
                )
                break

            try:
                payment = job_queue.get(timeout=0.75)
            except Empty:
                # Stay alive until poison/stop/retire — Queue.empty() is unreliable.
                continue

            if payment is None:
                try:
                    job_queue.put(None)
                except Exception:
                    pass
                event_queue.put(
                    {
                        "type": "worker_done",
                        "worker_id": worker_id,
                        "processed": processed_count,
                    }
                )
                break

            result = _process_one(
                driver,
                payment,
                worker_id,
                logger,
                step_delay_seconds,
                escalation_limit,
                allow_same_day_apply=allow_same_day_apply,
                allow_over_escalation_limit=allow_over_escalation_limit,
                ignore_same_day_declined=ignore_same_day_declined,
            )
            if result.get("status") == "needs_review":
                driver = _recover_saved_unverified(
                    driver,
                    result,
                    payment,
                    username,
                    password,
                    headless,
                    step_delay_seconds,
                    logger,
                )
            results.append(result)
            processed_count += 1
            write_results(results, output_csv)
            event_queue.put(
                {
                    "type": "result",
                    "worker_id": worker_id,
                    "index": processed_count,
                    "total": 0,
                    "result": result,
                }
            )

            if retire_event is not None and retire_event.is_set():
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": processed_count,
                        "retired": True,
                    }
                )
                break
    except Exception as exc:
        logger.exception("Worker %s failed: %s", worker_id, exc)
        event_queue.put(
            {
                "type": "worker_error",
                "worker_id": worker_id,
                "error": str(exc),
            }
        )
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        time.sleep(0.2)
