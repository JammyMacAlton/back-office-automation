"""Multiprocessing worker for parallel PrivateCompany2 collection payment processing."""

from __future__ import annotations

import logging
import os
import threading
import time
from multiprocessing import Queue
from pathlib import Path
from queue import Empty

from payment_core import (
    create_driver,
    load_config,
    load_escalation_limit,
    load_no_answer_waits,
    login,
    process_payment,
    save_no_answer_evidence,
    set_runs_dir,
    step_delay,
    write_results,
)
import payment_core

USER_STOP_FLAG = "user_stop.flag"
HEARTBEAT_SECONDS = 10.0

try:
    from command_center.payment_queue_worker import (
        emit_task_claimed,
        emit_task_release,
        emit_worker_error,
    )
    from command_center.privatecompany1_renderer import run_with_renderer_failsafe
except ImportError:
    emit_task_claimed = emit_task_release = emit_worker_error = None  # type: ignore
    run_with_renderer_failsafe = None  # type: ignore


def scrape_worker(**kwargs):
    os.environ["BOT_PAUSE_SECONDS"] = str(float(kwargs.get("step_delay_seconds") or 0))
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
    )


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
    driver_box: list,
    payment: dict,
    worker_id: int,
    logger: logging.Logger,
    step_delay_seconds: float,
    escalation_limit,
    username: str,
    password: str,
    *,
    headless: bool = False,
    stop_event=None,
) -> dict:
    holder = {"driver": driver_box[0]}

    def _run() -> dict:
        step_delay(step_delay_seconds)
        try:
            result = process_payment(
                holder["driver"],
                payment["loan_id"],
                payment["amount"],
                logger=logger,
                delay_seconds=step_delay_seconds,
                escalation_limit=escalation_limit,
                privatecompany2_store=payment.get("privatecompany2_store"),
                dealer=payment.get("dealer"),
                stop_event=stop_event,
                # 2026-11-11 (Grok): the no-answer re-check runs in _resolve_no_answer (user Stop flag,
                # heartbeat, config.ini waits) - NOT inside process_payment / the renderer failsafe.
                privatecompany1_recheck=False,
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

    if run_with_renderer_failsafe is None:
        result = _run()
    else:
        def refresh_fn() -> bool:
            try:
                holder["driver"].refresh()
                time.sleep(2.5)
                return True
            except Exception:
                return False

        def restart_fn() -> None:
            try:
                holder["driver"].quit()
            except Exception:
                pass
            new_driver = create_driver(headless=headless)
            login(new_driver, username, password, delay_seconds=step_delay_seconds)
            holder["driver"] = new_driver

        label = str(payment.get("loan_id") or "")
        result = run_with_renderer_failsafe(
            _run,
            refresh_fn=refresh_fn,
            restart_fn=restart_fn,
            logger=logger,
            item_label=label or "row",
        )

    driver_box[0] = holder["driver"]
    if payment_core.is_error_opening_page(result):
        # 2026-11-10 (Owner, loan <LOAN_ID>): never charged; own label instead of an error that vanished at the retry pass
        payment_core.mark_error_opening_page(result)
        logger.warning("Loan %s -> Error Opening Page (not charged)", payment.get("loan_id"))
    return result


def _user_stopped(stop_event, runs_path: Path | None) -> bool:
    """True only for an explicit user Stop (user_stop.flag in the run folder).

    Wind-down also sets stop_event, so stop_event alone must not count as a Stop.
    """
    if runs_path is not None:
        try:
            if (Path(runs_path) / USER_STOP_FLAG).is_file():
                return True
        except OSError:
            pass
    return False


def _resolve_no_answer(
    driver_box: list,
    payment: dict,
    first: dict,
    worker_id: int,
    logger,
    step_delay_seconds: float,
    escalation_limit,
    *,
    runs_path: Path,
    event_queue,
    stop_event,
) -> dict:
    """PrivateCompany1 re-check for this contract after a no-answer Submit. Never raises."""
    def user_stopped() -> bool:
        return _user_stopped(stop_event, runs_path)

    if user_stopped():
        out = payment_core.strip_internal(dict(first))
        out["status"] = "needs_review"
        out["message"] = "Bot stopped by user before the re-check - NOT charged again. " + str(out.get("message") or "")
        out["worker_id"] = worker_id
        return out

    try:
        try:
            payment_core.save_no_answer_evidence(driver_box[0], payment.get("loan_id", ""), runs_path, "first", logger)
        except Exception:
            pass

        def heartbeat(_info=None):
            try:
                event_queue.put({
                    "type": "progress",
                    "worker_id": worker_id,
                    "message": f"Loan {payment.get('loan_id', '')} no-answer re-check",
                    "activity": True,
                })
            except Exception:
                pass

        first_wait, second_wait = payment_core.load_no_answer_waits()
        # Heartbeat every HEARTBEAT_SECONDS for the whole check - waits AND the one re-charge -
        # so the 90s progress-stall watchdog never fires while this loan is being resolved.
        done = threading.Event()

        def _ticker():
            while not done.wait(HEARTBEAT_SECONDS):
                heartbeat()

        ticker = threading.Thread(target=_ticker, name=f"no-answer-heartbeat-{worker_id}", daemon=True)
        heartbeat()
        ticker.start()
        try:
            out = payment_core.recheck_no_answer(
                driver_box[0],
                payment,
                first,
                logger,
                delay_seconds=step_delay_seconds,
                escalation_limit=escalation_limit,
                stop_event=stop_event,
                wait_seconds=first_wait,
                second_wait_seconds=second_wait,
                runs_dir=runs_path,
                user_stopped=user_stopped,
                heartbeat=heartbeat,
            )
        finally:
            done.set()
            ticker.join(2)
    except Exception as exc:
        logger.warning("Loan %s re-check failed (%s) - stays Needs Review", payment.get("loan_id"), exc)
        out = payment_core.strip_internal(dict(first))
        out.setdefault("status", "needs_review")
        out["message"] = (
            f"Re-check failed ({type(exc).__name__}) - NOT charged again. " + str(out.get("message") or "")
        )
    out["worker_id"] = worker_id
    payment_core.strip_internal(out)
    return out


def _emit_result(event_queue, worker_id, index, total, result, output_csv, results) -> dict:
    """Write one finished loan (no provisional/held rows) and emit it for counting."""
    payment_core.strip_internal(result)
    result["worker_id"] = worker_id
    results.append(result)
    write_results(results, output_csv)
    event_queue.put(
        {
            "type": "result",
            "worker_id": worker_id,
            "index": index,
            "total": total,
            "result": result,
        }
    )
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
) -> None:
    runs_path = Path(runs_dir)
    set_runs_dir(runs_path)
    logger = _setup_worker_logger(worker_id, runs_path)
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"

    event_queue.put({"type": "worker_started", "worker_id": worker_id, "total": len(payments)})

    driver = None
    try:
        username, password = load_config(Path(config_path))
        escalation_limit = load_escalation_limit(Path(config_path))
        if stop_event.is_set():
            event_queue.put({"type": "worker_stopped", "worker_id": worker_id, "processed": 0})
            return

        driver = create_driver(headless=headless)
        login(driver, username, password, delay_seconds=step_delay_seconds)
        driver_box = [driver]

        for index, payment in enumerate(payments, start=1):
            if stop_event.is_set():
                event_queue.put(
                    {"type": "worker_stopped", "worker_id": worker_id, "processed": index - 1}
                )
                break

            result = _process_one(
                driver_box,
                payment,
                worker_id,
                logger,
                step_delay_seconds,
                escalation_limit,
                username,
                password,
                headless=headless,
                stop_event=stop_event,
            )
            driver = driver_box[0]
            if "_no_answer" in result:
                result = _resolve_no_answer(
                    driver_box, payment, result, worker_id, logger,
                    step_delay_seconds, escalation_limit,
                    runs_path=runs_path, event_queue=event_queue, stop_event=stop_event,
                )
            _emit_result(event_queue, worker_id, index, len(payments), result, output_csv, results)
        else:
            event_queue.put(
                {"type": "worker_done", "worker_id": worker_id, "processed": len(payments)}
            )
    except Exception as exc:
        logger.exception("Worker %s failed: %s", worker_id, exc)
        if emit_worker_error:
            emit_worker_error(event_queue, worker_id, exc, None)
        else:
            event_queue.put({"type": "worker_error", "worker_id": worker_id, "error": str(exc)})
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
) -> None:
    runs_path = Path(runs_dir)
    set_runs_dir(runs_path)
    logger = _setup_worker_logger(worker_id, runs_path)
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"
    processed_count = 0

    event_queue.put(
        {"type": "worker_started", "worker_id": worker_id, "total": 0, "mode": "queue"}
    )

    driver = None
    current_payment: dict | None = None
    try:
        username, password = load_config(Path(config_path))
        escalation_limit = load_escalation_limit(Path(config_path))
        if stop_event.is_set() or (retire_event is not None and retire_event.is_set()):
            event_queue.put({"type": "worker_stopped", "worker_id": worker_id, "processed": 0})
            return

        driver = create_driver(headless=headless)
        login(driver, username, password, delay_seconds=step_delay_seconds)
        driver_box = [driver]

        while True:
            if stop_event.is_set():
                if emit_task_release:
                    emit_task_release(event_queue, worker_id, current_payment)
                event_queue.put(
                    {"type": "worker_stopped", "worker_id": worker_id, "processed": processed_count}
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
                continue

            if payment is None:
                try:
                    job_queue.put(None)
                except Exception:
                    pass
                event_queue.put(
                    {"type": "worker_done", "worker_id": worker_id, "processed": processed_count}
                )
                break

            current_payment = payment
            if emit_task_claimed:
                emit_task_claimed(event_queue, worker_id, payment)

            result = _process_one(
                driver_box,
                payment,
                worker_id,
                logger,
                step_delay_seconds,
                escalation_limit,
                username,
                password,
                headless=headless,
                stop_event=stop_event,
            )
            driver = driver_box[0]
            current_payment = None
            # 2026-11-11: if Submit got no answer, re-check THIS loan now (not at end of list).
            if "_no_answer" in result:
                result = _resolve_no_answer(
                    driver_box, payment, result, worker_id, logger,
                    step_delay_seconds, escalation_limit,
                    runs_path=runs_path, event_queue=event_queue, stop_event=stop_event,
                )
            processed_count += 1
            _emit_result(event_queue, worker_id, processed_count, 0, result, output_csv, results)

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
        if emit_worker_error:
            emit_worker_error(event_queue, worker_id, exc, None)
        else:
            event_queue.put({"type": "worker_error", "worker_id": worker_id, "error": str(exc)})
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        time.sleep(0.2)
