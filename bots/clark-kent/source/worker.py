"""Multiprocessing worker for PrivateCompany1 CRM remove-processed-payments."""

from __future__ import annotations

import logging
import os
import time
from multiprocessing import Queue
from pathlib import Path
from queue import Empty

from payment_core import (
    create_driver,
    load_config,
    step_delay,
    process_payment,
    write_results,
    _merge_result_row,
)
from ck_10_history_notes import (
    close_worker_writers,
    persist_history_notes_from_result,
)


def _worker_driver(headless: bool, run_note_scrape: bool):
    """Note scrape uses page_load_strategy=none so History can be clicked while CRM loads."""
    pls = "none" if run_note_scrape else None
    return create_driver(headless=headless, page_load_strategy=pls)


def _ensure_analysis_privatecompany7_cache(
    runs_path: Path,
    config_path: str,
    *,
    headless: bool,
    worker_id: int,
    seed_rows: list | None = None,
) -> None:
    """PrivateCompany7 before PrivateCompany1 CRM — headed PrivateCompany7 fetch must not block CRM browser startup."""
    logger = logging.getLogger(f"worker.{worker_id}")
    try:
        from ck_a_privatecompany7 import ensure_privatecompany7_recording_cache, seed_privatecompany7_report_range_from_rows

        if seed_rows is not None:
            seed_privatecompany7_report_range_from_rows(runs_path, seed_rows)
        ensure_privatecompany7_recording_cache(
            runs_path,
            config_path,
            headless=headless,
            worker_id=worker_id,
        )
    except Exception as exc:
        logger.warning("CK-A-11 PrivateCompany7 prefetch skipped: %s", exc)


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

COMPLETED_QUOTES_FILENAME = "completed_quote_ids.txt"
JOB_COMPLETE_FLAG = "job_complete.flag"


def _completed_quotes_path(runs_dir: str | Path) -> Path:
    return Path(runs_dir) / COMPLETED_QUOTES_FILENAME


def _load_completed_quotes(runs_dir: str | Path) -> set[str]:
    path = _completed_quotes_path(runs_dir)
    if not path.is_file():
        return set()
    try:
        return {
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
    except OSError:
        return set()


def _mark_completed_quote(runs_dir: str | Path, quote_id: str) -> None:
    qid = str(quote_id or "").strip()
    if not qid:
        return
    path = _completed_quotes_path(runs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _load_completed_quotes(runs_dir)
    if qid in existing:
        return
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{qid}\n")


def _job_complete_flag_path(runs_dir: str | Path) -> Path:
    return Path(runs_dir) / JOB_COMPLETE_FLAG


def _is_job_complete(runs_dir: str | Path | None) -> bool:
    if not runs_dir:
        return False
    return _job_complete_flag_path(runs_dir).is_file()


def _skip_result(
    payment: dict,
    *,
    worker_id: int,
    message: str,
    quote_id: str = "",
) -> dict:
    qid = quote_id or str(payment.get("quote_id") or "").strip()
    return _merge_result_row(
        payment,
        {
            "quote_id": qid,
            "status": "success",
            "message": message,
            "summary_short": message,
            "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "worker_id": str(worker_id),
            "steps_run": "CK-1",
        },
    )


def scrape_worker(**kwargs):
    run_note_scrape = bool(kwargs.get("run_note_scrape", False))
    run_analysis = bool(kwargs.get("run_analysis", False))
    notes_since = str(kwargs.get("notes_since") or "").strip()
    notes_export_path = kwargs.get("notes_export_path")
    notes_manifest_export_path = kwargs.get("notes_manifest_export_path")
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
            total_jobs=int(kwargs.get("total_jobs") or 0),
            run_note_scrape=run_note_scrape,
            run_analysis=run_analysis,
            notes_since=notes_since,
            notes_export_path=notes_export_path,
            notes_manifest_export_path=notes_manifest_export_path,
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
        run_note_scrape=run_note_scrape,
        run_analysis=run_analysis,
        notes_since=notes_since,
        notes_export_path=notes_export_path,
        notes_manifest_export_path=notes_manifest_export_path,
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

    try:
        from step_emit import StepEmitHandler

        step_handler = StepEmitHandler(
            runs_dir / f"steps_worker_{worker_id}.jsonl",
            worker_id=worker_id,
            run_id=runs_dir.name,
        )
        logger.addHandler(step_handler)
        core_logger.addHandler(step_handler)
    except Exception:
        logger.warning("Step telemetry unavailable", exc_info=True)

    return logger


def _process_one(
    driver_box: list,
    payment: dict,
    worker_id: int,
    username: str,
    password: str,
    logger: logging.Logger,
    step_delay_seconds: float,
    event_queue: Queue,
    *,
    headless: bool = False,
    finished_quotes: dict[str, dict] | None = None,
    runs_dir: str | Path | None = None,
    total_jobs: int = 0,
    stop_event=None,
    run_note_scrape: bool = False,
    run_analysis: bool = False,
    notes_since: str = "",
    notes_export_path: str | None = None,
    notes_manifest_export_path: str | None = None,
) -> dict:
    holder = {"driver": driver_box[0]}
    quote_id = str(payment.get("quote_id") or "").strip()
    pipeline_attempt = {"n": 0}

    if stop_event is not None and stop_event.is_set():
        return _skip_result(
            payment,
            worker_id=worker_id,
            quote_id=quote_id,
            message="Skipped — job stop requested before opening policy.",
        )

    if runs_dir and _is_job_complete(runs_dir):
        return _skip_result(
            payment,
            worker_id=worker_id,
            quote_id=quote_id,
            message="Skipped — job already complete (did not open policy).",
        )

    if runs_dir and total_jobs > 0:
        completed = _load_completed_quotes(runs_dir)
        if len(completed) >= total_jobs and quote_id and quote_id not in completed:
            logger.warning(
                "Quote %s SKIPPED — job already complete (%s/%s quotes done)",
                quote_id,
                len(completed),
                total_jobs,
            )
            return _skip_result(
                payment,
                worker_id=worker_id,
                quote_id=quote_id,
                message="Skipped — job already complete (extra queue item).",
            )

    if runs_dir and quote_id and quote_id in _load_completed_quotes(runs_dir):
        logger.warning(
            "Quote %s SKIPPED — already completed by another worker this run "
            "(shared %s)",
            quote_id,
            COMPLETED_QUOTES_FILENAME,
        )
        return _merge_result_row(
            payment,
            {
                "quote_id": quote_id,
                "status": "success",
                "message": "Duplicate skip — already completed by another worker this run.",
                "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "worker_id": str(worker_id),
            },
        )

    if finished_quotes is not None and quote_id:
        prior = finished_quotes.get(quote_id)
        if prior and prior.get("status") == "success":
            logger.warning(
                "Quote %s SKIPPED — already succeeded earlier in this run "
                "(duplicate queue item; likely re-queue/rescue wave). Prior: %s",
                quote_id,
                prior.get("message", "")[:120],
            )
            dup = _merge_result_row(
                payment,
                {
                    **prior,
                    "message": (
                        f"Duplicate skip — already processed successfully this run. "
                        f"{prior.get('message', '')}"
                    ),
                    "worker_id": str(worker_id),
                    "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                },
            )
            return dup
        if prior:
            logger.warning(
                "Quote %s RE-ATTEMPT — prior status=%s (re-queued after crash/stop)",
                quote_id,
                prior.get("status"),
            )

    def _run() -> dict:
        pipeline_attempt["n"] += 1
        if stop_event is not None and stop_event.is_set():
            return _skip_result(
                payment,
                worker_id=worker_id,
                quote_id=quote_id,
                message="Skipped — job stop requested (did not run pipeline).",
            )
        if pipeline_attempt["n"] > 1:
            logger.warning(
                "Quote %s FULL PIPELINE RETRY #%s — entire CK-1→CK-5 run again "
                "(renderer failsafe restarted browser)",
                quote_id or "?",
                pipeline_attempt["n"],
            )
        else:
            logger.info(
                "=== Quote %s START (worker %s) program=%r payment_date=%r ===",
                quote_id or "?",
                worker_id,
                payment.get("program_name"),
                payment.get("payment_date"),
            )
        step_delay(step_delay_seconds, holder["driver"], kind="ui")
        row = dict(payment)
        if run_note_scrape:
            row["run_note_scrape"] = "true"
        if notes_since:
            row["notes_since"] = notes_since
        # Analysis Mode is a run-level toggle; payment_core reads it
        # per row, so stamp it on every row like note scrape does.
        if run_analysis:
            row["run_analysis"] = "true"
        try:
            result = process_payment(
                holder["driver"],
                row,
                delay_seconds=step_delay_seconds,
            )
        except Exception as exc:
            result = _merge_result_row(
                payment,
                {
                    "quote_id": payment.get("quote_id", ""),
                    "status": "error",
                    "message": f"Error: {exc}",
                    "processed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                },
            )
            logger.exception("Quote %s failed: %s", payment.get("quote_id"), exc)
        if runs_dir and run_note_scrape:
            persist_history_notes_from_result(
                result,
                runs_dir,
                worker_id,
                export_path=notes_export_path,
                manifest_export_path=notes_manifest_export_path,
            )
        result["worker_id"] = worker_id
        logger.info(
            "=== Quote %s END status=%s steps=%s attempt=%s ===",
            quote_id or "?",
            result.get("status"),
            result.get("steps_run", ""),
            pipeline_attempt["n"],
        )
        if finished_quotes is not None and quote_id:
            finished_quotes[quote_id] = result
        if runs_dir and quote_id and result.get("status") == "success":
            _mark_completed_quote(runs_dir, quote_id)
        return result

    if run_with_renderer_failsafe is None or (
        stop_event is not None and stop_event.is_set()
    ):
        result = _run()
    else:
        def refresh_fn() -> bool:
            if stop_event is not None and stop_event.is_set():
                return False
            try:
                holder["driver"].refresh()
                time.sleep(2.5)
                return True
            except Exception:
                return False

        def restart_fn() -> None:
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Stop requested — not restarting Chrome")
            try:
                holder["driver"].quit()
            except Exception:
                pass
            holder["driver"] = _worker_driver(headless, run_note_scrape)

        label = str(payment.get("quote_id") or "")
        result = run_with_renderer_failsafe(
            _run,
            refresh_fn=refresh_fn,
            restart_fn=restart_fn,
            logger=logger,
            item_label=label or "row",
        )
        if pipeline_attempt["n"] > 1:
            logger.warning(
                "Quote %s finished after %s pipeline attempt(s) — status=%s",
                label or "?",
                pipeline_attempt["n"],
                result.get("status"),
            )

    driver_box[0] = holder["driver"]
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
    run_note_scrape: bool = False,
    run_analysis: bool = False,
    notes_since: str = "",
    notes_export_path: str | None = None,
    notes_manifest_export_path: str | None = None,
) -> None:
    runs_path = Path(runs_dir)
    logger = _setup_worker_logger(worker_id, runs_path)
    # QoL-03/04: drawer step delay is max ceiling for payment_core.step_delay
    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay_seconds or 0))
    os.environ["CK_WORKER_ID"] = str(int(worker_id))
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"
    finished_quotes: dict[str, dict] = {}

    event_queue.put({"type": "worker_started", "worker_id": worker_id, "total": len(payments)})

    driver = None
    try:
        username, password = load_config(Path(config_path))
        if stop_event.is_set():
            event_queue.put({"type": "worker_stopped", "worker_id": worker_id, "processed": 0})
            return

        if run_analysis:
            _ensure_analysis_privatecompany7_cache(
                runs_path,
                config_path,
                headless=headless,
                worker_id=worker_id,
                seed_rows=payments,
            )

        driver = _worker_driver(headless, run_note_scrape)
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
                username,
                password,
                logger,
                step_delay_seconds,
                event_queue,
                headless=headless,
                finished_quotes=finished_quotes,
                runs_dir=runs_path,
                run_note_scrape=run_note_scrape,
                run_analysis=run_analysis,
                notes_since=notes_since,
                notes_export_path=notes_export_path,
                notes_manifest_export_path=notes_manifest_export_path,
            )
            driver = driver_box[0]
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
                {"type": "worker_done", "worker_id": worker_id, "processed": len(payments)}
            )
    except Exception as exc:
        logger.exception("Worker %s failed: %s", worker_id, exc)
        if emit_worker_error:
            emit_worker_error(event_queue, worker_id, exc, None)
        else:
            event_queue.put({"type": "worker_error", "worker_id": worker_id, "error": str(exc)})
    finally:
        if run_note_scrape:
            close_worker_writers(runs_path, worker_id)
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        time.sleep(0.2)



def _disk_quotes_finished(runs_dir: str | Path, total_jobs: int) -> bool:
    """True when every queued quote has been marked done on disk."""
    try:
        total = int(total_jobs or 0)
    except (TypeError, ValueError):
        return False
    if total <= 0:
        return False
    return len(_load_completed_quotes(runs_dir)) >= total


def _exit_worker_quotes_finished(logger, event_queue, worker_id: int, processed_count: int, total_jobs: int) -> None:
    """Leave the queue loop so this worker's browser can close.

    The hub only poisons the queue after it decides the job is finished. If that
    signal never lands, workers otherwise sit in queue.get forever with Chrome open
    and the run never reaches COMPLETE / Findings / process exit (2026-09-30).
    """
    logger.info(
        "Worker %s — all %s quotes are on disk; closing this browser",
        worker_id,
        total_jobs,
    )
    event_queue.put(
        {"type": "worker_done", "worker_id": worker_id, "processed": processed_count}
    )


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
    total_jobs: int = 0,
    run_note_scrape: bool = False,
    run_analysis: bool = False,
    notes_since: str = "",
    notes_export_path: str | None = None,
    notes_manifest_export_path: str | None = None,
) -> None:
    runs_path = Path(runs_dir)
    logger = _setup_worker_logger(worker_id, runs_path)
    # QoL-03/04: drawer step delay is max ceiling for payment_core.step_delay
    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay_seconds or 0))
    os.environ["CK_WORKER_ID"] = str(int(worker_id))
    results: list[dict] = []
    output_csv = runs_path / f"worker_{worker_id}_results.csv"
    processed_count = 0
    finished_quotes: dict[str, dict] = {}

    event_queue.put(
        {"type": "worker_started", "worker_id": worker_id, "total": 0, "mode": "queue"}
    )

    driver = None
    current_payment: dict | None = None
    try:
        username, password = load_config(Path(config_path))
        if stop_event.is_set() or (retire_event is not None and retire_event.is_set()):
            event_queue.put({"type": "worker_stopped", "worker_id": worker_id, "processed": 0})
            return

        if _disk_quotes_finished(runs_path, total_jobs):
            _exit_worker_quotes_finished(
                logger, event_queue, worker_id, processed_count, total_jobs
            )
            return

        if run_analysis:
            _ensure_analysis_privatecompany7_cache(
                runs_path,
                config_path,
                headless=headless,
                worker_id=worker_id,
            )

        driver = _worker_driver(headless, run_note_scrape)
        driver_box = [driver]

        while True:
            if _disk_quotes_finished(runs_path, total_jobs):
                _exit_worker_quotes_finished(
                    logger, event_queue, worker_id, processed_count, total_jobs
                )
                break
            if stop_event.is_set():
                if emit_task_release:
                    emit_task_release(event_queue, worker_id, current_payment)
                event_queue.put(
                    {"type": "worker_stopped", "worker_id": worker_id, "processed": processed_count}
                )
                break
            if retire_event is not None and retire_event.is_set():
                if emit_task_release and current_payment:
                    emit_task_release(event_queue, worker_id, current_payment)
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

            if stop_event.is_set() or _is_job_complete(runs_path):
                quote_id = str(payment.get("quote_id") or "").strip()
                logger.warning(
                    "Discarding queue item %s — job complete/stop (did not open policy)",
                    quote_id or "?",
                )
                break

            current_payment = payment
            if emit_task_claimed:
                emit_task_claimed(event_queue, worker_id, payment)

            result = _process_one(
                driver_box,
                payment,
                worker_id,
                username,
                password,
                logger,
                step_delay_seconds,
                event_queue,
                headless=headless,
                finished_quotes=finished_quotes,
                runs_dir=runs_path,
                total_jobs=total_jobs,
                stop_event=stop_event,
                run_note_scrape=run_note_scrape,
                run_analysis=run_analysis,
                notes_since=notes_since,
                notes_export_path=notes_export_path,
                notes_manifest_export_path=notes_manifest_export_path,
            )
            driver = driver_box[0]
            current_payment = None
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
        if emit_worker_error:
            emit_worker_error(event_queue, worker_id, exc, current_payment)
        else:
            event_queue.put({"type": "worker_error", "worker_id": worker_id, "error": str(exc)})
    finally:
        if run_note_scrape:
            close_worker_writers(runs_path, worker_id)
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        time.sleep(0.2)
