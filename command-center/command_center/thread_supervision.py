"""
Thread-safe queue supervision for Command Center adapters using threading.Queue.

Re-queue in-flight work on worker crash, rescue waves when all worker threads die
with queue leftover, and track worker_in_flight for task claim / release.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

MAX_DRAIN_WAVES = 3


def _lock(st: dict) -> threading.RLock:
    lock = st.get("_supervision_lock")
    if lock is None:
        lock = threading.RLock()
        st["_supervision_lock"] = lock
    return lock


def item_id_from_dict(item: dict, extra_keys: tuple[str, ...] = ()) -> str:
    """Resolve a stable id from common CSV / result column names."""
    keys = (
        "row",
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


def item_id_from_event(ev: dict, id_keys: tuple[str, ...]) -> str:
    for key in id_keys:
        val = ev.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    result = ev.get("result") or {}
    if isinstance(result, dict):
        return item_id_from_dict(result, id_keys)
    return ""


def build_item_index(items: list, extra_keys: tuple[str, ...] = ()) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for item in items:
        iid = item_id_from_dict(item if isinstance(item, dict) else {}, extra_keys)
        if iid:
            index[iid] = item if isinstance(item, dict) else {"id": iid}
    return index


def init_supervision_fields(
    st: dict,
    *,
    items: list,
    worker_target: int,
    id_keys: tuple[str, ...] = ("row", "quote_id", "loan_id"),
    queue_key: str = "job_queue",
) -> None:
    with _lock(st):
        st.setdefault("worker_in_flight", {})
        st.setdefault("drain_waves", 0)
        st["run_worker_target"] = max(1, int(worker_target))
        st["item_by_id"] = build_item_index(items, id_keys)
        st["_supervision_queue_key"] = queue_key
        st["_supervision_id_keys"] = id_keys
        st.setdefault("threads", [])


def _queue(st: dict):
    key = st.get("_supervision_queue_key") or "job_queue"
    return st.get(key) or st.get("task_queue")


def _queue_payload(st: dict, iid: str, fallback: dict | None) -> Any:
    row = (st.get("item_by_id") or {}).get(iid) or fallback
    if isinstance(row, dict) and "_queue_payload" in row:
        return row["_queue_payload"]
    return row


def queue_remaining(st: dict) -> int:
    q = _queue(st)
    if q is None:
        return 0
    try:
        return int(q.qsize())
    except Exception:
        return 0


def done_ids(st: dict, id_keys: tuple[str, ...] | None = None) -> set[str]:
    keys = id_keys or tuple(st.get("_supervision_id_keys") or ("row", "quote_id", "loan_id"))
    done: set[str] = set()
    for row in st.get("results") or []:
        if not isinstance(row, dict):
            continue
        iid = item_id_from_dict(row, keys)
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
    with _lock(st):
        id_keys = tuple(st.get("_supervision_id_keys") or ("row", "quote_id", "loan_id"))
        if iid in done_ids(st, id_keys):
            return False
        q = _queue(st)
        if q is None:
            return False
        payload = _queue_payload(st, iid, fallback)
        if not payload:
            payload = {"row": iid, "quote_id": iid, "loan_id": iid}
        try:
            q.put(payload)
            return True
        except Exception:
            return False


def release_in_flight(st: dict, reason: str = "") -> int:
    with _lock(st):
        count = 0
        inflight = st.get("worker_in_flight") or {}
        for wid, iid in list(inflight.items()):
            if iid:
                if requeue_item(st, iid, reason=reason or f"worker {wid} released"):
                    count += 1
            inflight[wid] = ""
        return count


def handle_worker_error(st: dict, ev: dict, id_keys: tuple[str, ...]) -> str:
    with _lock(st):
        wid = ev.get("worker_id")
        inflight = st.get("worker_in_flight") or {}
        iid = item_id_from_event(ev, id_keys) or str(inflight.get(wid) or "").strip()
        if wid is not None:
            inflight[wid] = ""
        if iid:
            requeue_item(st, iid, reason=f"worker {wid} crashed")
        return iid


def set_worker_in_flight(st: dict, worker_id: int, item_id: str) -> None:
    with _lock(st):
        st.setdefault("worker_in_flight", {})[worker_id] = (item_id or "").strip()


def clear_worker_in_flight(st: dict, worker_id: int) -> None:
    with _lock(st):
        st.setdefault("worker_in_flight", {})[worker_id] = ""


def threads_alive(st: dict) -> bool:
    threads = st.get("threads") or []
    return any(t.is_alive() for t in threads)


def try_spawn_rescue_wave(
    st: dict,
    spawn_fn: Callable[[int], None],
    *,
    emit: Callable[[dict], None] | None = None,
    max_waves: int = MAX_DRAIN_WAVES,
) -> bool:
    with _lock(st):
        if st.get("stop_event") is not None and st["stop_event"].is_set():
            return False
        remaining = queue_remaining(st) + len(
            [q for q in (st.get("worker_in_flight") or {}).values() if q]
        )
        if remaining <= 0:
            return False
        if int(st.get("drain_waves") or 0) >= max_waves:
            return False

        release_in_flight(st, reason="rescue wave prep")
        st["drain_waves"] = int(st.get("drain_waves") or 0) + 1
        rescue_count = max(1, min(4, int(st.get("run_worker_target") or 1)))
        wave = st["drain_waves"]
        target = rescue_count

    for index in range(1, target + 1):
        spawn_fn(index)
    if emit is not None:
        emit(
            {
                "type": "log",
                "message": (
                    f"Rescue wave {wave}/{max_waves} spawned "
                    f"({target} worker(s)) for ~{remaining} leftover job(s)."
                ),
            }
        )
    return True


def supervise_until_idle(
    st: dict,
    *,
    spawn_fn: Callable[[int], None],
    emit: Callable[[dict], None] | None = None,
    poll_sleep: float = 0.2,
    max_waves: int = MAX_DRAIN_WAVES,
) -> None:
    """Supervise worker threads: rescue when all threads dead + work remains."""
    while True:
        if threads_alive(st):
            time.sleep(poll_sleep)
            continue
        if try_spawn_rescue_wave(st, spawn_fn, emit=emit, max_waves=max_waves):
            time.sleep(0.3)
            continue
        break
