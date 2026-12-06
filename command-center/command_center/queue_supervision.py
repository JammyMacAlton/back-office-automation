"""
Shared queue supervision for Command Center adapters (Upload reference pattern).

Re-queue in-flight work on worker crash, rescue waves when all workers die
with queue leftover, and track worker_in_flight for task_claim / release.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

USER_STOP_FLAG_FILENAME = "user_stop.flag"

MAX_DRAIN_WAVES = 3
RETRY_PASS_MAX_WORKERS = 4
COMPLETED_QUOTES_FILENAME = "completed_quote_ids.txt"


def item_id_from_dict(item: dict, extra_keys: tuple[str, ...] = ()) -> str:
    """Resolve a stable id from common CSV / result column names."""
    keys = (
        "quote_id",
        "QuoteId",
        "Quote ID",
        "loan_id",
        "Loan Id",
        "Loan ID",
        *extra_keys,
    )
    for key in keys:
        val = item.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def item_composite_id(item: dict, fields: tuple[str, ...]) -> str:
    """Join field values into one queue/result id (e.g. quote + pmt date)."""
    parts: list[str] = []
    for field in fields:
        val = item.get(field)
        if val is None or not str(val).strip():
            return ""
        parts.append(str(val).strip())
    return "|".join(parts)


def item_row_id(
    item: dict,
    id_keys: tuple[str, ...] = (),
    *,
    composite_fields: tuple[str, ...] | None = None,
) -> str:
    if composite_fields:
        cid = item_composite_id(item, composite_fields)
        if cid:
            return cid
    return item_id_from_dict(item, id_keys)


def item_id_from_event(
    ev: dict,
    id_keys: tuple[str, ...],
    *,
    composite_fields: tuple[str, ...] | None = None,
) -> str:
    rid = str(ev.get("row_id") or "").strip()
    if rid:
        return rid
    for key in id_keys:
        val = ev.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    result = ev.get("result") or {}
    if isinstance(result, dict):
        return item_row_id(result, id_keys, composite_fields=composite_fields)
    return ""


def build_item_index(
    items: list,
    extra_keys: tuple[str, ...] = (),
    *,
    composite_fields: tuple[str, ...] | None = None,
) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for item in items:
        row = item if isinstance(item, dict) else {}
        iid = item_row_id(row, extra_keys, composite_fields=composite_fields)
        if iid:
            index[iid] = row if row else {"id": iid}
    return index


def dedupe_items(
    items: list,
    id_keys: tuple[str, ...] = (),
    *,
    composite_fields: tuple[str, ...] | None = None,
) -> list:
    """Keep first row per item id so the job queue matches total_jobs."""
    seen: set[str] = set()
    out: list = []
    for item in items:
        row = item if isinstance(item, dict) else {}
        iid = item_row_id(row, id_keys, composite_fields=composite_fields)
        if iid:
            if iid in seen:
                continue
            seen.add(iid)
        out.append(item)
    return out


def mark_user_stop(st: dict) -> None:
    """Record an explicit user Stop (distinct from worker wind-down stop_event)."""
    st["user_stop"] = True
    stop = st.get("stop_event")
    if stop is not None:
        stop.set()
    runs_dir = st.get("runs_dir")
    if runs_dir:
        try:
            flag_dir = Path(runs_dir)
            flag_dir.mkdir(parents=True, exist_ok=True)
            (flag_dir / USER_STOP_FLAG_FILENAME).write_text("1", encoding="utf-8")
        except OSError:
            pass
    # Drop pending QuoteIds so a surviving worker cannot dequeue the next row.
    flushed = flush_job_queue(st)
    st["_stop_queue_flushed"] = flushed
    runs_dir = st.get("runs_dir")
    if runs_dir:
        try:
            flag_dir = Path(runs_dir)
            flag_dir.mkdir(parents=True, exist_ok=True)
            (flag_dir / "job_complete.flag").write_text("1", encoding="utf-8")
        except OSError:
            pass


def user_requested_stop(st: dict) -> bool:
    return bool(st.get("user_stop"))


def mark_item_completed(st: dict) -> int:
    """One queue item finished (every worker result event), including duplicate skips."""
    n = int(st.get("queue_items_completed") or 0) + 1
    st["queue_items_completed"] = n
    return n


def jobs_complete(st: dict) -> bool:
    total = int(st.get("total_jobs") or 0)
    completed = int(st.get("queue_items_completed") or 0)
    return total > 0 and completed >= total


def job_run_analysis(st: dict) -> bool:
    if st.get("run_analysis"):
        return True
    extras = st.get("worker_extras") or {}
    raw = extras.get("run_analysis")
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(raw)


def disk_quotes_complete(st: dict) -> bool:
    """True when workers wrote enough quote ids to completed_quote_ids.txt (CK-A recovery)."""
    total = int(st.get("total_jobs") or 0)
    if total <= 0:
        return False
    runs_dir = st.get("runs_dir")
    if not runs_dir:
        return False
    path = Path(runs_dir) / COMPLETED_QUOTES_FILENAME
    if not path.is_file():
        return False
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return False
    return len(set(lines)) >= total


def flush_job_queue(st: dict) -> int:
    """Drop all pending queue items (job complete or user Stop).

    Brief retries cover Windows multiprocessing.Queue items that have been
    put() but are not yet visible to get_nowait().
    """
    q = _queue(st)
    if q is None:
        return 0
    discarded = 0
    idle_rounds = 0
    while idle_rounds < 5:
        try:
            item = q.get_nowait()
        except Exception:
            idle_rounds += 1
            time.sleep(0.02)
            continue
        idle_rounds = 0
        if item is None:
            continue
        discarded += 1
    return discarded


def init_supervision_fields(
    st: dict,
    *,
    items: list,
    worker_target: int,
    id_keys: tuple[str, ...] = ("quote_id", "loan_id"),
    composite_fields: tuple[str, ...] | None = None,
    queue_key: str = "job_queue",
) -> None:
    st.setdefault("worker_in_flight", {})
    st.setdefault("drain_waves", 0)
    st.setdefault("queue_items_completed", 0)
    st["run_worker_target"] = max(1, int(worker_target))
    st["item_by_id"] = build_item_index(
        items, id_keys, composite_fields=composite_fields
    )
    st["_supervision_queue_key"] = queue_key
    st["_supervision_id_keys"] = id_keys
    st["_supervision_composite_fields"] = composite_fields


def _queue(st: dict):
    key = st.get("_supervision_queue_key") or "job_queue"
    return st.get(key) or st.get("task_queue")


def queue_remaining(st: dict) -> int:
    """Best-effort queue depth for logging only — unreliable on Windows after dequeue."""
    q = _queue(st)
    if q is None:
        return 0
    try:
        return int(q.qsize())
    except Exception:
        return 0


def pending_job_count(st: dict) -> int:
    """Rows still needing a result — do not use qsize() for supervision decisions."""
    total = int(st.get("total_jobs") or 0)
    done = max(len(st.get("results") or []), int(st.get("queue_items_completed") or 0))
    return max(0, total - done)


def _has_in_flight_work(st: dict) -> bool:
    inflight = st.get("worker_in_flight") or {}
    return any(str(v or "").strip() for v in inflight.values())


def done_ids(st: dict, id_keys: tuple[str, ...] | None = None) -> set[str]:
    keys = id_keys or tuple(st.get("_supervision_id_keys") or ("quote_id", "loan_id"))
    composite = st.get("_supervision_composite_fields")
    done: set[str] = set()
    for row in st.get("results") or []:
        if not isinstance(row, dict):
            continue
        iid = item_row_id(row, keys, composite_fields=composite)
        if iid:
            done.add(iid)
    return done


def requeue_item(
    st: dict,
    item_id: str,
    *,
    reason: str = "",
    fallback: dict | None = None,
) -> bool:
    iid = (item_id or "").strip()
    if not iid:
        return False
    if st.get("finishing") or jobs_complete(st):
        return False
    id_keys = tuple(st.get("_supervision_id_keys") or ("quote_id", "loan_id"))
    if iid in done_ids(st, id_keys):
        return False
    q = _queue(st)
    if q is None:
        return False
    row = (st.get("item_by_id") or {}).get(iid) or fallback
    if not row:
        row = {"quote_id": iid, "QuoteId": iid, "loan_id": iid}
    try:
        q.put(row)
        return True
    except Exception:
        return False


def release_in_flight(st: dict, reason: str = "") -> int:
    count = 0
    inflight = st.get("worker_in_flight") or {}
    for wid, iid in list(inflight.items()):
        if iid:
            if requeue_item(st, iid, reason=reason or f"worker {wid} released"):
                count += 1
        inflight[wid] = ""
    return count


def handle_worker_error(
    st: dict,
    ev: dict,
    id_keys: tuple[str, ...],
    *,
    composite_fields: tuple[str, ...] | None = None,
) -> str:
    wid = ev.get("worker_id")
    inflight = st.get("worker_in_flight") or {}
    cf = composite_fields if composite_fields is not None else st.get(
        "_supervision_composite_fields"
    )
    iid = item_id_from_event(ev, id_keys, composite_fields=cf) or str(
        inflight.get(wid) or ""
    ).strip()
    if wid is not None:
        inflight[wid] = ""
    if iid and not st.get("finishing") and not jobs_complete(st):
        requeue_item(st, iid, reason=f"worker {wid} crashed")
    return iid


def try_spawn_rescue_wave(
    st: dict,
    spawn_fn: Callable[[int], None],
    *,
    emit: Callable[[dict], None] | None = None,
    max_waves: int = MAX_DRAIN_WAVES,
) -> bool:
    if st.get("stop_event") is not None and st["stop_event"].is_set():
        return False
    if st.get("finishing") or jobs_complete(st):
        return False
    # Quotes already on disk: respawning would reopen Chrome after the job is done.
    if disk_quotes_complete(st):
        return False
    release_in_flight(st, reason="rescue wave prep")
    pending = pending_job_count(st)
    if pending <= 0:
        return False
    if int(st.get("drain_waves") or 0) >= max_waves:
        return False

    st["drain_waves"] = int(st.get("drain_waves") or 0) + 1
    rescue_count = max(1, min(4, int(st.get("run_worker_target") or 1)))
    for index in range(1, rescue_count + 1):
        spawn_fn(index)
    if emit is not None:
        q_depth = queue_remaining(st)
        emit(
            {
                "type": "log",
                "message": (
                    f"Rescue wave {st['drain_waves']}/{max_waves} spawned "
                    f"({rescue_count} worker(s)) for ~{pending} pending job(s)"
                    + (f" (queue depth ~{q_depth})" if q_depth else "")
                    + "."
                ),
            }
        )
    return True


def supervise_until_idle(
    st: dict,
    *,
    drain_once: Callable[[], bool],
    finish: Callable[[], None],
    spawn_rescue: Callable[[], bool],
    poll_sleep: float = 0.2,
) -> None:
    """Legacy loop without wind-down — prefer supervise_with_winddown."""
    supervise_with_winddown(
        st,
        drain_once=drain_once,
        finish=finish,
        spawn_rescue=spawn_rescue,
        emit=None,
        force_after_sec=999999.0,
        poll_sleep=poll_sleep,
    )


def results_complete(st: dict) -> bool:
    """True when every job row has a result record."""
    total = int(st.get("total_jobs") or 0)
    if total <= 0:
        return False
    return len(st.get("results") or []) >= total


def work_remaining(st: dict) -> bool:
    """True while jobs still need results or a worker holds in-flight work."""
    if results_complete(st):
        return False
    if pending_job_count(st) > 0:
        return True
    if _has_in_flight_work(st):
        return True
    return not jobs_complete(st)


def should_force_progress_stall_finish(
    st: dict,
    *,
    last_result_at: float,
    progress_stall_after_sec: float,
) -> bool:
    """True when workers are alive but result progress has stalled below total_jobs."""
    if st.get("finishing"):
        return False
    total = int(st.get("total_jobs") or 0)
    if total <= 0 or results_complete(st):
        return False
    last_activity = float(st.get("last_worker_activity_at") or 0.0)
    last_progress = max(last_result_at, last_activity)
    if (time.monotonic() - last_progress) < progress_stall_after_sec:
        return False
    return any(p.is_alive() for p in st.get("processes") or [])


def should_start_finishing(st: dict) -> bool:
    """True when all queue work is accounted for and workers should wind down."""
    if st.get("finishing"):
        return False
    total = int(st.get("total_jobs") or 0)
    if total <= 0:
        return False
    if jobs_complete(st):
        return True
    if job_run_analysis(st) and disk_quotes_complete(st):
        return True
    return results_complete(st)


def signal_task_queue_workers_done(
    st: dict,
    emit: Callable[[dict], None] | None = None,
) -> None:
    """Stop accepting work, flush leftovers, and poison the shared queue.

    Sets stop_event so workers do not take new loans, but that is NOT a user Stop.
    An explicit user Stop is mark_user_stop, which also writes user_stop.flag.
    The no-answer re-check ignores stop_event unless that flag is present.
    """
    st["finishing"] = True
    stop = st.get("stop_event")
    if stop is not None:
        stop.set()
    runs_dir = st.get("runs_dir")
    if runs_dir:
        try:
            flag_dir = Path(runs_dir)
            flag_dir.mkdir(parents=True, exist_ok=True)
            (flag_dir / "job_complete.flag").write_text("1", encoding="utf-8")
        except OSError:
            pass
    flushed = flush_job_queue(st)
    if flushed and emit is not None:
        emit(
            {
                "type": "log",
                "message": (
                    f"Discarded {flushed} leftover queue item(s) — job complete."
                ),
            }
        )
    completed = int(st.get("queue_items_completed") or len(st.get("results") or []))
    total = int(st.get("total_jobs") or 0)
    if emit is not None:
        attempted = len(st.get("results") or [])
        emit(
            {
                "type": "finishing",
                "counters": {
                    "Total": total,
                    "Attempted": attempted,
                    "Remaining": 0,
                },
                "message": (
                    f"All {completed}/{total} scraped — saving output and closing workers."
                ),
            }
        )
        emit(
            {
                "type": "log",
                "message": (
                    f"All {completed}/{total} queue items done — closing workers."
                ),
            }
        )
    q = _queue(st)
    worker_count = len(st.get("processes") or [])
    if q is not None:
        for _ in range(worker_count + 4):
            try:
                q.put(None)
            except Exception:
                pass


def wait_workers_dead(st: dict, *, timeout: float = 3.0) -> int:
    """Block until worker processes exit. Returns how many are still alive."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if not any(p.is_alive() for p in (st.get("processes") or [])):
            return 0
        time.sleep(0.1)
    return sum(1 for p in (st.get("processes") or []) if p.is_alive())


def force_terminate_workers(st: dict) -> int:
    """Hard-stop any worker processes still alive after wind-down."""
    killed = 0
    for proc in st.get("processes") or []:
        if proc.is_alive():
            try:
                proc.terminate()
                killed += 1
            except OSError:
                pass
    wait_workers_dead(st, timeout=2.0)
    for proc in st.get("processes") or []:
        if proc.is_alive():
            try:
                proc.kill()
            except OSError:
                pass
    wait_workers_dead(st, timeout=1.0)
    return killed


def start_transient_retry_pass(
    st: dict,
    *,
    should_retry_message: Callable[[str], bool],
    result_id_keys: tuple[str, ...],
    emit: Callable[[dict], None] | None = None,
    spawn_workers: Callable[[int], int] | None = None,
    max_workers: int = RETRY_PASS_MAX_WORKERS,
) -> bool:
    """
    Re-queue rows with transient mechanical errors once before finish.

    Returns True when work was re-queued and the supervisor should continue.
    """
    if st.get("retry_pass_done"):
        return False

    results = list(st.get("results") or [])
    transient = [
        row
        for row in results
        if str(row.get("status") or "").lower() == "error"
        and should_retry_message(str(row.get("message") or ""))
    ]
    if not transient:
        return False

    composite = st.get("_supervision_composite_fields")
    remove_ids: set[str] = set()
    for row in transient:
        iid = item_row_id(row, result_id_keys, composite_fields=composite)
        if iid:
            remove_ids.add(iid)
    if not remove_ids:
        return False

    st["results"] = [
        row
        for row in results
        if item_row_id(row, result_id_keys, composite_fields=composite) not in remove_ids
    ]
    removed_count = len(results) - len(st["results"])
    st["queue_items_completed"] = max(
        0, int(st.get("queue_items_completed") or 0) - removed_count
    )

    st["finishing"] = False
    stop = st.get("stop_event")
    if stop is not None:
        try:
            stop.clear()
        except Exception:
            pass

    runs_dir = st.get("runs_dir")
    if runs_dir:
        try:
            (Path(runs_dir) / "job_complete.flag").unlink(missing_ok=True)
        except OSError:
            pass

    requeued = 0
    item_by_id = st.get("item_by_id") or {}
    for iid in remove_ids:
        row = item_by_id.get(iid)
        if row and requeue_item(
            st,
            iid,
            reason="transient error retry pass",
            fallback=row,
        ):
            requeued += 1
    if requeued <= 0:
        return False

    st["retry_pass_done"] = True

    if emit is not None:
        emit(
            {
                "type": "log",
                "message": (
                    f"Retry pass: {requeued} transient error(s) re-queued "
                    f"(max {max_workers} workers)."
                ),
            }
        )

    if spawn_workers:
        spawn_workers(min(requeued, max_workers))
    return True


def supervise_with_winddown(
    st: dict,
    *,
    drain_once: Callable[[], bool],
    finish: Callable[[], None],
    spawn_rescue: Callable[[], bool] | None = None,
    emit: Callable[[dict], None] | None = None,
    force_after_sec: float = 45.0,
    poll_sleep: float = 0.2,
    stall_after_sec: float = 30.0,
    progress_stall_after_sec: float = 90.0,
    before_finish: Callable[[], bool] | None = None,
) -> None:
    """
    Drain worker events, wind down when all jobs complete, force-terminate stragglers,
    then call finish() (Twilio, cleanup, done event).
    """
    while True:
        wind_down_started = 0.0
        last_result_count = len(st.get("results") or [])
        last_result_at = time.monotonic()
        while True:
            try:
                drain_once()
            except Exception as exc:  # noqa: BLE001 - one bad event must not skip _finish
                if emit is not None:
                    emit({
                        "type": "log",
                        "message": (
                            "Supervisor kept running after a drain error "
                            f"({type(exc).__name__}: {exc})."
                        ),
                    })
            stop = st.get("stop_event")
            if stop is not None and stop.is_set() and not st.get("finishing"):
                flush_job_queue(st)
                force_terminate_workers(st)
                break

            result_count = len(st.get("results") or [])
            if result_count != last_result_count:
                last_result_count = result_count
                last_result_at = time.monotonic()

            alive = any(p.is_alive() for p in st.get("processes") or [])

            # finishing can already be set (prior signal, outer-loop restart) while
            # wind_down_started is still 0. Without this, force-terminate never runs
            # and workers hold Chrome forever.
            if st.get("finishing") and not wind_down_started:
                wind_down_started = time.monotonic()

            if should_start_finishing(st):
                signal_task_queue_workers_done(st, emit)
                wind_down_started = time.monotonic()
            elif (
                not st.get("finishing")
                and results_complete(st)
                and (time.monotonic() - last_result_at) >= stall_after_sec
            ):
                if emit is not None:
                    emit(
                        {
                            "type": "log",
                            "message": (
                                "Completion watchdog — all rows accounted for, "
                                "forcing worker wind-down."
                            ),
                        }
                    )
                signal_task_queue_workers_done(st, emit)
                wind_down_started = time.monotonic()
            elif (
                progress_stall_after_sec > 0
                and should_force_progress_stall_finish(
                    st,
                    last_result_at=last_result_at,
                    progress_stall_after_sec=progress_stall_after_sec,
                )
            ):
                if emit is not None:
                    emit(
                        {
                            "type": "log",
                            "message": (
                                "Progress stall — no new results; forcing incomplete "
                                "worker wind-down."
                            ),
                        }
                    )
                signal_task_queue_workers_done(st, emit)
                wind_down_started = time.monotonic()

            if alive:
                if st.get("finishing") and wind_down_started:
                    if (time.monotonic() - wind_down_started) > force_after_sec:
                        if emit is not None:
                            emit(
                                {
                                    "type": "log",
                                    "message": "Force-closing leftover workers.",
                                }
                            )
                        force_terminate_workers(st)
                        break
                time.sleep(poll_sleep)
                continue

            if spawn_rescue and spawn_rescue():
                time.sleep(0.3)
                continue
            break

        drain_once()
        if before_finish and before_finish():
            continue
        break
    finish()
