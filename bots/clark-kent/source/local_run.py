"""Local CSV run for Remove Processed Payments Bot (GUI + CLI)."""

from __future__ import annotations

import csv
import os
import sys
import threading
import time
from multiprocessing import Event, Process, Queue
from pathlib import Path
from typing import Callable

SCRIPT_DIR = Path(__file__).resolve().parent
HUB_ROOT = SCRIPT_DIR.parent.parent.parent
if str(HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(HUB_ROOT))

from payment_core import (  # noqa: E402
    read_payments,
    split_into_chunks,
    write_results,
)
from worker import payment_worker  # noqa: E402

EmitFn = Callable[[str], None]


def _noop_emit(_message: str) -> None:
    return None


def run(
    *,
    csv_path: str | Path,
    config_path: str | Path,
    output_path: str | Path,
    worker_count: int = 1,
    headless: bool = False,
    step_delay_seconds: float = 0,
    emit: EmitFn | None = None,
    stop_event: threading.Event | None = None,
) -> list[dict]:
    log = emit or _noop_emit
    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay_seconds or 0))
    csv_file = Path(csv_path)
    cfg = Path(config_path)
    out = Path(output_path)
    runs_dir = out.parent / "runs" / time.strftime("%Y%m%d_%H%M%S")
    runs_dir.mkdir(parents=True, exist_ok=True)

    rows = read_payments(csv_file)
    chunks = split_into_chunks(rows, max(1, int(worker_count)))
    mp_stop = Event()
    if stop_event is not None:

        def _watch() -> None:
            while not stop_event.is_set():
                time.sleep(0.25)
            mp_stop.set()

        threading.Thread(target=_watch, daemon=True).start()

    event_queue: Queue = Queue()
    processes: list[Process] = []
    log(f"Starting {len(chunks)} worker(s) for {len(rows)} quote(s).")

    for worker_id, chunk in enumerate(chunks, start=1):
        if not chunk:
            continue
        proc = Process(
            target=payment_worker,
            kwargs={
                "worker_id": worker_id,
                "payments": chunk,
                "config_path": str(cfg),
                "headless": headless,
                "runs_dir": str(runs_dir),
                "event_queue": event_queue,
                "stop_event": mp_stop,
                "step_delay_seconds": step_delay_seconds,
            },
        )
        proc.start()
        processes.append(proc)
        time.sleep(0.4)

    all_results: list[dict] = []
    done_workers = 0
    while done_workers < len(processes):
        if stop_event and stop_event.is_set():
            mp_stop.set()
        try:
            msg = event_queue.get(timeout=0.5)
        except Exception:
            if all(not p.is_alive() for p in processes):
                break
            continue
        kind = msg.get("type")
        if kind == "result":
            result = msg.get("result") or {}
            all_results.append(result)
            qid = result.get("quote_id", "")
            status = result.get("status", "")
            detail = result.get("message", "")
            log(f"[W{result.get('worker_id')}] {qid} — {status}: {detail}")
        elif kind in ("worker_done", "worker_stopped", "worker_error"):
            if kind == "worker_error":
                log(f"Worker error: {msg.get('error', '')}")
            done_workers += 1

    for proc in processes:
        proc.join(timeout=5)
        if proc.is_alive():
            proc.terminate()

    write_results(all_results, out)
    log(f"Wrote {len(all_results)} row(s) to {out}")
    return all_results


def run_single(
    *,
    quote_id: str,
    config_path: str | Path,
    headless: bool = False,
    step_delay_seconds: float = 0,
    emit: EmitFn | None = None,
) -> dict:
    from payment_core import create_driver, load_config, login, process_payment

    log = emit or _noop_emit
    os.environ["BOT_PAUSE_SECONDS"] = str(float(step_delay_seconds or 0))
    cfg = Path(config_path)
    username, password = load_config(cfg)
    driver = create_driver(headless=headless)
    try:
        log("Logging into PrivateCompany1 CRM…")
        login(driver, username, password, delay_seconds=step_delay_seconds)
        log(f"Processing Quote ID {quote_id}…")
        result = process_payment(
            driver,
            {"quote_id": quote_id},
            delay_seconds=step_delay_seconds,
        )
        log(f"Done — {result.get('status')}: {result.get('message')}")
        return result
    finally:
        try:
            driver.quit()
        except Exception:
            pass
