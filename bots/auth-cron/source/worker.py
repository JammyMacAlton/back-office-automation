"""Multiprocessing worker for Auth Cron (chunked + RAM Efficiency queue)."""

from __future__ import annotations

import logging
import os
import time

try:
    # Bounded browser shutdown — driver.quit() can block forever on a wedged
    # Chrome, hanging the worker and preventing the run from finishing.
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

from multiprocessing import Queue
from pathlib import Path
from queue import Empty

from auth_core import (
    BrowserSessionLost,
    StopRequested,
    authorize_payment,
    create_driver,
    is_driver_alive,
    load_config,
    login,
    step_delay,
    write_results,
)

try:
    from command_center.payment_queue_worker import (
        emit_task_claimed,
        emit_worker_error,
    )
except ImportError:
    emit_task_claimed = emit_worker_error = None  # type: ignore


# 2026-10-27: a row that timed out before the payment dialog opened goes to the back of the queue once,
# and is not tried again until this many seconds later (gives the CRM time to recover).
RETRY_DELAY_SECONDS = 60

# 2026-10-27 outage brake (Owner approved idea 4): when the CRM stops answering, every worker pauses instead of burning rows.
# Workers are separate processes, so they share one small file per worker in the run folder (epoch times of their recent
# timeouts). BRAKE_TIMEOUTS timeouts from at least BRAKE_WORKERS workers within BRAKE_WINDOW_S = all pause BRAKE_PAUSE_S
# after the latest one. Nothing is skipped or charged; Stop still works during the pause.
BRAKE_TIMEOUTS = 3
BRAKE_WORKERS = 2
BRAKE_WINDOW_S = 60.0
BRAKE_PAUSE_S = 120.0
_BRAKE_DIR = "outage_brake"
# 2026-12-05 (12/04 + 12/05 runs cut short): the brake pause (120 s) is longer than Command Center's 90 s progress-stall
# watchdog, which saw no results, forced a wind-down mid-pause and discarded the queue (12/05 Auth Inhouse: 295 rows
# never attempted). Every wait now sends an "activity" heartbeat at least this often - the same signal PrivateCompany2
# Collection Cron's no-answer check uses - so the watchdog only fires on a run that is really stuck.
HEARTBEAT_EVERY_S = 20.0


def _wait_with_heartbeat(until: float, stop_event, event_queue, worker_id: int, why: str) -> None:
    """Sleep until `until` (epoch) or Stop, telling the supervisor this worker is alive every HEARTBEAT_EVERY_S."""
    last_beat = 0.0
    while time.time() < until and not stop_event.is_set():
        if time.time() - last_beat >= HEARTBEAT_EVERY_S:
            last_beat = time.time()
            try:
                event_queue.put({"type": "progress", "worker_id": worker_id, "message": why, "activity": True})
            except Exception:  # noqa: BLE001 - a heartbeat must never stop a worker
                pass
        time.sleep(min(1.0, HEARTBEAT_EVERY_S, max(0.0, until - time.time())))


# 2026-12-05 (Owner: "Fix that issue too"): 12/05 Auth Inhouse lost 4 rows (<QUOTE_IDS>) whose
# Authorize was clicked but whose result read was cut short by the run wind-down. After the click, only an explicit
# user Stop (this flag, written by Command Center's Stop) may end the read - same rule as PrivateCompany2 Collection Cron.
USER_STOP_FLAG = "user_stop.flag"


def _user_stop_check(runs_path: Path):
    def user_stopped() -> bool:
        try:
            return (Path(runs_path) / USER_STOP_FLAG).is_file()
        except Exception:  # noqa: BLE001
            return False
    return user_stopped


def _result_heartbeat(event_queue, worker_id: int):
    def beat() -> None:
        event_queue.put({"type": "progress", "worker_id": worker_id,
                         "message": "reading the Authorize result", "activity": True})
    return beat


def record_timeout(runs_dir, worker_id: int, now: float | None = None) -> None:
    """Remember one 'CRM did not answer' timeout of this worker (keeps the last few minutes only)."""
    try:
        now = time.time() if now is None else now
        d = Path(runs_dir) / _BRAKE_DIR
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"worker_{worker_id}.txt"
        old = []
        if p.exists():
            old = [float(x) for x in p.read_text(encoding="utf-8").split() if x.strip()]
        keep = [t for t in old if now - t < BRAKE_WINDOW_S + BRAKE_PAUSE_S] + [now]
        tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
        tmp.write_text("\n".join(f"{t:.3f}" for t in keep), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001 - the brake is a bonus; never stop a worker over it
        pass


def brake_until(runs_dir, now: float | None = None) -> tuple[float, int, int]:
    """(pause-until epoch or 0, timeouts in the window, workers they came from), read from every worker's file."""
    now = time.time() if now is None else now
    times, workers = [], set()
    try:
        for p in (Path(runs_dir) / _BRAKE_DIR).glob("worker_*.txt"):
            for x in p.read_text(encoding="utf-8").split():
                t = float(x)
                if now - BRAKE_WINDOW_S - BRAKE_PAUSE_S <= t <= now:
                    times.append((t, p.stem))
    except Exception:  # noqa: BLE001
        return 0.0, 0, 0
    times.sort()
    # the brake holds while some 60 s window ending at a recent timeout had enough timeouts from enough workers
    best_until, best_n, best_w = 0.0, 0, 0
    for t_end, _w in times:
        win = [(t, w) for t, w in times if t_end - BRAKE_WINDOW_S <= t <= t_end]
        ws = {w for _t, w in win}
        if len(win) >= BRAKE_TIMEOUTS and len(ws) >= BRAKE_WORKERS and t_end + BRAKE_PAUSE_S > best_until:
            best_until, best_n, best_w = t_end + BRAKE_PAUSE_S, len(win), len(ws)
    return (best_until, best_n, best_w) if best_until > now else (0.0, best_n, best_w)


def scrape_worker(**kwargs):
    """Command Center trampoline — bot_runner.run_worker calls this name."""
    job_queue = kwargs.get("job_queue")
    if job_queue is not None:
        return queue_auth_worker(
            worker_id=int(kwargs["worker_id"]),
            job_queue=job_queue,
            config_path=str(kwargs["config_path"]),
            headless=bool(kwargs.get("headless", False)),
            runs_dir=str(kwargs["runs_dir"]),
            event_queue=kwargs["event_queue"],
            stop_event=kwargs["stop_event"],
            retire_event=kwargs.get("retire_event"),
            step_delay_seconds=float(kwargs.get("step_delay_seconds") or 0),
            payment_type=str(kwargs.get("payment_type") or "Finance Payment"),
            method_source=str(kwargs.get("method_source") or "Credit Card"),
            allow_recent_payment_apply=bool(
                kwargs.get("allow_recent_payment_apply", False)
            ),
        )
    return auth_worker(
        worker_id=int(kwargs["worker_id"]),
        rows=list(kwargs.get("rows") or kwargs.get("payments") or []),
        config_path=str(kwargs["config_path"]),
        headless=bool(kwargs.get("headless", False)),
        runs_dir=str(kwargs["runs_dir"]),
        event_queue=kwargs["event_queue"],
        stop_event=kwargs["stop_event"],
        step_delay_seconds=float(kwargs.get("step_delay_seconds") or 0),
        payment_type=str(kwargs.get("payment_type") or "Finance Payment"),
        method_source=str(kwargs.get("method_source") or "Credit Card"),
        allow_recent_payment_apply=bool(
            kwargs.get("allow_recent_payment_apply", False)
        ),
    )


def _setup_worker_logger(worker_id: int, runs_dir: Path) -> logging.Logger:
    runs_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"worker.{worker_id}")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    handler = logging.FileHandler(runs_dir / f"worker_{worker_id}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    return logger


def _process_one(
    driver,
    row: dict,
    worker_id: int,
    logger: logging.Logger,
    step_delay_seconds: float,
    stop_event,
    payment_type: str,
    method_source: str,
    allow_recent_payment_apply: bool = False,
    *,
    user_stopped=None,
    heartbeat=None,
) -> dict:
    step_delay(step_delay_seconds, stop_event)
    try:
        result = authorize_payment(
            driver,
            row,
            delay_seconds=step_delay_seconds,
            worker_id=worker_id,
            logger=logger,
            stop_event=stop_event,
            payment_type=payment_type,
            method_source=method_source,
            allow_recent_payment_apply=allow_recent_payment_apply,
            user_stopped=user_stopped,
            heartbeat=heartbeat,
        )
    except StopRequested:
        raise
    except Exception as exc:
        if isinstance(exc, BrowserSessionLost) and not is_driver_alive(driver):
            raise
        result = {
            "quote_id": row.get("quote_id", ""),
            "policy_no": row.get("policy_no", ""),
            "amount": row.get("amount", ""),
            "status": "error",
            "message": f"Error: {exc}",
            "timestamp": time.strftime("%m-%d-%y %H:%M"),
        }
        logger.exception(
            "Quote %s failed — skipping to next (browser stays open): %s",
            row.get("quote_id"),
            exc,
        )
    result["worker_id"] = str(worker_id)
    return result


def auth_worker(
    worker_id: int,
    rows: list[dict[str, str]],
    config_path: str,
    headless: bool,
    runs_dir: str,
    event_queue: Queue,
    stop_event,
    step_delay_seconds: float = 0,
    payment_type: str = "Finance Payment",
    method_source: str = "Credit Card",
    allow_recent_payment_apply: bool = False,
) -> None:
    runs_path = Path(runs_dir)
    logger = _setup_worker_logger(worker_id, runs_path)
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"

    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay_seconds or 0))

    event_queue.put(
        {
            "type": "worker_started",
            "worker_id": worker_id,
            "total": len(rows),
        }
    )

    driver = None
    processed_count = 0
    try:
        username, password = load_config(Path(config_path))
        if stop_event.is_set():
            raise StopRequested("Stop requested")
        driver = create_driver(headless=headless, worker_id=worker_id)
        if stop_event.is_set():
            raise StopRequested("Stop requested")
        login(
            driver,
            username,
            password,
            delay_seconds=step_delay_seconds,
            stop_event=stop_event,
        )

        for index, row in enumerate(rows, start=1):
            if stop_event.is_set():
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": index - 1,
                    }
                )
                break

            try:
                result = _process_one(
                    driver,
                    row,
                    worker_id,
                    logger,
                    step_delay_seconds,
                    stop_event,
                    payment_type,
                    method_source,
                    allow_recent_payment_apply,
                    user_stopped=_user_stop_check(runs_path),
                    heartbeat=_result_heartbeat(event_queue, worker_id),
                )
            except StopRequested:
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": processed_count,
                    }
                )
                break
            except BrowserSessionLost as exc:
                if not is_driver_alive(driver):
                    result = {
                        "quote_id": row.get("quote_id", ""),
                        "policy_no": row.get("policy_no", ""),
                        "amount": row.get("amount", ""),
                        "status": "error",
                        "message": f"Browser closed: {exc}",
                        "timestamp": time.strftime("%m-%d-%y %H:%M"),
                        "worker_id": str(worker_id),
                    }
                    results.append(result)
                    write_results(results, output_csv)
                    event_queue.put(
                        {
                            "type": "result",
                            "worker_id": worker_id,
                            "index": index,
                            "total": len(rows),
                            "result": result,
                        }
                    )
                    event_queue.put(
                        {
                            "type": "worker_stopped",
                            "worker_id": worker_id,
                            "processed": index,
                        }
                    )
                    break
                raise

            results.append(result)
            processed_count = index
            write_results(results, output_csv)
            event_queue.put(
                {
                    "type": "result",
                    "worker_id": worker_id,
                    "index": index,
                    "total": len(rows),
                    "result": result,
                }
            )
        else:
            event_queue.put(
                {
                    "type": "worker_done",
                    "worker_id": worker_id,
                    "processed": len(rows),
                }
            )
    except StopRequested:
        event_queue.put(
            {
                "type": "worker_stopped",
                "worker_id": worker_id,
                "processed": processed_count,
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
            safe_quit(driver)
        time.sleep(0.2)


def queue_auth_worker(
    worker_id: int,
    job_queue: Queue,
    config_path: str,
    headless: bool,
    runs_dir: str,
    event_queue: Queue,
    stop_event,
    retire_event=None,
    step_delay_seconds: float = 0,
    payment_type: str = "Finance Payment",
    method_source: str = "Credit Card",
    allow_recent_payment_apply: bool = False,
) -> None:
    """Pull rows from a shared queue until empty, stopped, or retired (RAM Efficiency)."""
    runs_path = Path(runs_dir)
    logger = _setup_worker_logger(worker_id, runs_path)
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"
    processed_count = 0

    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay_seconds or 0))

    event_queue.put(
        {
            "type": "worker_started",
            "worker_id": worker_id,
            "total": 0,
            "mode": "queue",
        }
    )

    driver = None
    current_row: dict | None = None
    try:
        username, password = load_config(Path(config_path))
        if stop_event.is_set() or (retire_event is not None and retire_event.is_set()):
            event_queue.put(
                {
                    "type": "worker_stopped",
                    "worker_id": worker_id,
                    "processed": 0,
                }
            )
            return

        driver = create_driver(headless=headless, worker_id=worker_id)
        login(
            driver,
            username,
            password,
            delay_seconds=step_delay_seconds,
            stop_event=stop_event,
        )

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
                row = job_queue.get(timeout=0.75)
            except Empty:
                continue

            if row is None:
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

            # 2026-10-27 outage brake: the CRM stopped answering for several workers at once - hold this row until it recovers
            until, n_to, n_w = brake_until(runs_path)
            if until:
                logger.warning(
                    "[Worker %s] CRM outage brake: %s timeouts from %s workers in %ss - pausing until %s",
                    worker_id, n_to, n_w, int(BRAKE_WINDOW_S), time.strftime("%H:%M:%S", time.localtime(until)),
                )
                _wait_with_heartbeat(until, stop_event, event_queue, worker_id,
                                     "CRM outage brake - paused until " + time.strftime("%H:%M:%S", time.localtime(until)))

            # 2026-10-27 timeout retry: a requeued row waits until its retry time (max 60 s, Stop still works)
            retry_after = float(row.get("_retry_after") or 0) if isinstance(row, dict) else 0.0
            if retry_after:
                _wait_with_heartbeat(retry_after, stop_event, event_queue, worker_id, "waiting to retry a timed-out row")
            if stop_event.is_set():
                try:
                    job_queue.put(row)   # hand it back; the stop path below reports this worker stopped
                except Exception:
                    pass
                continue

            current_row = row
            if emit_task_claimed:
                emit_task_claimed(event_queue, worker_id, row)

            try:
                result = _process_one(
                    driver,
                    row,
                    worker_id,
                    logger,
                    step_delay_seconds,
                    stop_event,
                    payment_type,
                    method_source,
                    allow_recent_payment_apply,
                    user_stopped=_user_stop_check(runs_path),
                    heartbeat=_result_heartbeat(event_queue, worker_id),
                )
            except StopRequested:
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": processed_count,
                    }
                )
                break
            except BrowserSessionLost as exc:
                result = {
                    "quote_id": row.get("quote_id", ""),
                    "policy_no": row.get("policy_no", ""),
                    "amount": row.get("amount", ""),
                    "status": "error",
                    "message": f"Browser closed: {exc}",
                    "timestamp": time.strftime("%m-%d-%y %H:%M"),
                    "worker_id": str(worker_id),
                }
                results.append(result)
                write_results(results, output_csv)
                event_queue.put(
                    {
                        "type": "result",
                        "worker_id": worker_id,
                        "index": processed_count + 1,
                        "total": 0,
                        "result": result,
                    }
                )
                event_queue.put(
                    {
                        "type": "worker_stopped",
                        "worker_id": worker_id,
                        "processed": processed_count + 1,
                    }
                )
                break

            retry_ok = bool(result.pop("retry_ok", False)) if isinstance(result, dict) else False
            if retry_ok:
                record_timeout(runs_path, worker_id)     # feeds the shared outage brake
            if retry_ok and not row.get("_retried"):
                # Timed out before the payment dialog opened - nothing was charged. Back of the queue, once.
                retry_row = dict(row)
                retry_row["_retried"] = 1
                retry_row["_retry_after"] = time.time() + RETRY_DELAY_SECONDS
                job_queue.put(retry_row)
                current_row = None
                logger.info(
                    "[Worker %s] Quote %s: timeout before the payment form - retrying once later",
                    worker_id,
                    row.get("quote_id", ""),
                )
                continue
            if row.get("_retried") and str(result.get("status", "")).startswith("error"):
                result["message"] = f"{result.get('message', '')} (retried once)"

            results.append(result)
            processed_count += 1
            current_row = None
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
        if emit_worker_error:
            emit_worker_error(event_queue, worker_id, exc, current_row)
        else:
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
