"""
Thread-based RAM Efficiency supervisor for standalone conversion bot.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from memory_stats import get_memory_stats, is_sluggish, is_smooth

STAGGER_SECONDS = 2.5
STAGGER_HIGH_RAM_SECONDS = 5.0
RAMP_INTERVAL_SEC = 10.0
SCALE_DOWN_COOLDOWN_SEC = 12.0
SCALE_UP_COOLDOWN_SEC = 8.0
IN_FLIGHT_STALL_SEC = 600.0
MANUAL_IN_FLIGHT_STALL_SEC = 180.0
DEAD_CHROMEDRIVER_GRACE_SEC = 8.0

SpawnFn = Callable[[int, threading.Event, float], threading.Thread | None]
LogFn = Callable[[str], None]


def alive_slots(st: dict) -> list[dict]:
    slots = st.get("worker_slots") or []
    return [s for s in slots if s.get("thread") and s["thread"].is_alive()]


def start_worker_count(st: dict) -> int:
    mem0 = st.get("_mem0") or get_memory_stats()
    max_workers = int(st.get("max_workers") or 1)
    return 1 if is_sluggish(mem0, None) else min(2, max_workers)


def queue_has_jobs(st: dict) -> bool:
    """True when the conversion queue still has a row to take (FS-B36).

    Missing queued_fn means unknown — allow spawn so older callers keep working.
    """
    fn = st.get("queued_fn")
    if not callable(fn):
        return True
    try:
        return bool(fn())
    except Exception:
        return True


def live_chromedriver_count(st: dict | None = None) -> int:
    """How many chromedriver.exe processes are up (0 = in-flight Selenium is dead)."""
    fn = (st or {}).get("chromedriver_count_fn")
    if callable(fn):
        try:
            return int(fn() or 0)
        except Exception:
            return 0
    try:
        mem = get_memory_stats()
        return int(mem.get("chromedriver_count") or 0)
    except Exception:
        return 0


def _quit_live(st: dict) -> None:
    fn = st.get("quit_live_fn")
    if not callable(fn):
        return
    try:
        fn()
    except Exception:
        pass


def watch_in_flight_stall(
    threads_fn: Callable[[], list[threading.Thread]],
    *,
    work_left_fn: Callable[[], bool],
    queued_fn: Callable[[], bool],
    quit_live_fn: Callable[[], None],
    stop_event: threading.Event | None,
    log: LogFn,
    stall_sec: float = MANUAL_IN_FLIGHT_STALL_SEC,
) -> None:
    """FS-B36 manual: quit live Chrome when queue is empty but a row is still in flight."""
    empty_queue_since = 0.0
    while True:
        threads = threads_fn() or []
        alive = [t for t in threads if getattr(t, "is_alive", lambda: False)()]
        if not alive:
            return
        if stop_event is not None and stop_event.is_set():
            return
        try:
            work_left = bool(work_left_fn())
            queued = bool(queued_fn())
        except Exception:
            work_left = False
            queued = True
        if work_left and not queued:
            now = time.monotonic()
            if not empty_queue_since:
                empty_queue_since = now
            elif stall_sec > 0 and (now - empty_queue_since) >= stall_sec:
                log(
                    f"FS-B36 manual: in-flight stall ({int(stall_sec)}s) with empty queue — "
                    "quitting live Chrome so the row can finish or FAIL onto Fixes."
                )
                try:
                    quit_live_fn()
                except Exception:
                    pass
                return
        else:
            empty_queue_since = 0.0
        time.sleep(0.25)


def spawn_slot(st: dict, spawn_fn: SpawnFn, stagger_sec: float) -> dict | None:
    if st.get("stop_event") and st["stop_event"].is_set():
        return None
    if st.get("finishing"):
        return None
    if not queue_has_jobs(st):
        return None
    if int(st.get("spawn_count") or 0) >= int(st.get("max_spawns") or 12):
        return None
    if len(alive_slots(st)) >= int(st.get("max_workers") or 1):
        return None

    wid = int(st.get("next_worker_id") or 1)
    st["next_worker_id"] = wid + 1
    st["spawn_count"] = int(st.get("spawn_count") or 0) + 1
    retire_event = threading.Event()
    thread = spawn_fn(wid, retire_event, stagger_sec)
    if thread is None:
        return None
    slot = {"worker_id": wid, "thread": thread, "retire_event": retire_event}
    st.setdefault("worker_slots", []).append(slot)
    return slot


def autoscale_tick(st: dict, spawn_fn: SpawnFn, log: LogFn) -> None:
    mem = get_memory_stats()
    chrome = float(mem.get("chrome_mb") or 0) if mem.get("ok") else None
    prev = st.get("prev_chrome_mb")
    sluggish = is_sluggish(mem, prev)
    if mem.get("ok") and int(mem.get("system_percent") or 0) >= 78:
        st["high_ram_streak"] = int(st.get("high_ram_streak") or 0) + 1
    else:
        st["high_ram_streak"] = 0
    if st["high_ram_streak"] >= 2:
        sluggish = True

    alive = alive_slots(st)
    n = len(alive)
    floor = 1
    now = time.monotonic()
    if st.get("finishing"):
        return

    work_left_fn: Callable[[], bool] = st.get("work_left_fn") or (lambda: False)
    if not work_left_fn():
        st["finishing"] = True
        return

    stagger = STAGGER_HIGH_RAM_SECONDS if sluggish else STAGGER_SECONDS

    if sluggish and n > floor and (now - float(st.get("last_scale_down") or 0)) >= SCALE_DOWN_COOLDOWN_SEC:
        for slot in alive:
            if not slot["retire_event"].is_set():
                slot["retire_event"].set()
                st["last_scale_down"] = now
                log(
                    f"RAM Efficiency: workers {n} -> {n - 1} "
                    f"(high RAM {mem.get('system_percent', '?')}%)"
                )
                break
    elif (
        not sluggish
        and is_smooth(mem)
        and work_left_fn()
        and queue_has_jobs(st)
        and n < int(st.get("max_workers") or 1)
        and (now - float(st.get("last_scale_up") or 0)) >= SCALE_UP_COOLDOWN_SEC
        and (now - float(st.get("last_scale_down") or 0)) >= SCALE_DOWN_COOLDOWN_SEC
    ):
        spawned = spawn_slot(st, spawn_fn, stagger)
        if spawned:
            st["last_scale_up"] = now
            log(
                f"RAM Efficiency: workers {n} -> {n + 1} "
                f"(maximizing toward {st['max_workers']})"
            )

    if chrome is not None:
        st["prev_chrome_mb"] = chrome


def supervise_ram_efficiency(
    st: dict,
    spawn_fn: SpawnFn,
    *,
    log: LogFn,
    on_active_workers: Callable[[int], None] | None = None,
) -> None:
    mem0 = st.get("_mem0") or get_memory_stats()
    st["_mem0"] = mem0
    st.setdefault("worker_slots", [])
    st.setdefault("prev_chrome_mb", float(mem0.get("chrome_mb") or 0) if mem0.get("ok") else None)
    st.setdefault("last_scale_down", 0.0)
    st.setdefault("last_scale_up", 0.0)
    st.setdefault("high_ram_streak", 0)
    st.setdefault("spawn_count", 0)
    st.setdefault("finishing", False)

    log(f"RAM Efficiency: starting up to {st['max_workers']} worker(s) based on live RAM.")

    start_n = start_worker_count(st)
    stagger = STAGGER_HIGH_RAM_SECONDS if is_sluggish(mem0, None) else STAGGER_SECONDS
    for i in range(start_n):
        spawn_slot(st, spawn_fn, stagger)
        if i < start_n - 1:
            time.sleep(stagger)

    last_ramp = time.monotonic()
    wind_down_started = 0.0
    empty_queue_since = 0.0
    stall_sec = float(st.get("in_flight_stall_sec") or IN_FLIGHT_STALL_SEC)

    while True:
        alive = alive_slots(st)
        if on_active_workers:
            on_active_workers(len(alive))

        if st.get("stop_event") and st["stop_event"].is_set():
            log("RAM Efficiency: Stop — quitting live Chrome so in-flight Selenium can unwind.")
            _quit_live(st)
            for slot in alive:
                slot["retire_event"].set()
            break

        work_left_fn: Callable[[], bool] = st.get("work_left_fn") or (lambda: False)
        queued = queue_has_jobs(st)
        if not work_left_fn():
            if not st.get("finishing"):
                st["finishing"] = True
                wind_down_started = time.monotonic()
                log("RAM Efficiency: all rows attempted — closing workers.")
                for slot in alive:
                    slot["retire_event"].set()
            if not alive_slots(st):
                break
            if wind_down_started and (time.monotonic() - wind_down_started) > 120:
                log("RAM Efficiency: wind-down timeout — continuing.")
                _quit_live(st)
                break
            time.sleep(0.25)
            continue

        if work_left_fn() and not queued:
            if not alive:
                log(
                    "RAM Efficiency: queue empty and no live workers — "
                    "not launching Chrome for leftover in-flight rows."
                )
                break
            now = time.monotonic()
            if not empty_queue_since:
                empty_queue_since = now
            dead_grace = float(
                st.get("dead_chromedriver_grace_sec") or DEAD_CHROMEDRIVER_GRACE_SEC
            )
            waited = now - empty_queue_since
            if live_chromedriver_count(st) <= 0 and waited >= dead_grace:
                log(
                    "RAM Efficiency: chromedriver gone with empty queue and a row still "
                    "in flight — quitting so leftover FAIL writes without waiting for Stop."
                )
                _quit_live(st)
                break
            if stall_sec > 0 and waited >= stall_sec:
                log(
                    f"RAM Efficiency: in-flight stall ({int(stall_sec)}s) with empty queue — "
                    "quitting live Chrome so the row can FAIL onto Fixes."
                )
                _quit_live(st)
                break
            time.sleep(0.25)
            continue

        empty_queue_since = 0.0

        if work_left_fn() and not alive and not st.get("finishing"):
            spawned = spawn_slot(st, spawn_fn, stagger)
            if spawned:
                log("RAM Efficiency: respawning worker (none alive, queued work remains).")
            else:
                log("RAM Efficiency: cannot respawn (cap, empty queue, or finishing).")
                break
            last_ramp = time.monotonic()
            time.sleep(0.5)
            continue

        now = time.monotonic()
        if work_left_fn() and not st.get("finishing") and (now - last_ramp) >= RAMP_INTERVAL_SEC:
            last_ramp = now
            autoscale_tick(st, spawn_fn, log)

        time.sleep(0.25)

    deadline = time.monotonic() + 30
    while alive_slots(st) and time.monotonic() < deadline:
        if on_active_workers:
            on_active_workers(len(alive_slots(st)))
        time.sleep(0.2)
