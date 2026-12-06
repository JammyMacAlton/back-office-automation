"""
Shared RAM Efficiency supervisor for Command Center source bots.

Manual mode stays in each adapter. RAM mode: shared job_queue + dynamic
spawn/retire based on live system RAM / Chrome footprint.
"""

from __future__ import annotations

import threading
import time
from multiprocessing import Event, Process, Queue
from pathlib import Path
from typing import Any, Callable

from command_center.bot_runner import run_worker
from command_center import queue_supervision as qs

try:
    from command_center.memory_stats import get_memory_stats
except ImportError:  # pragma: no cover
    from memory_stats import get_memory_stats  # type: ignore[no-redef]

STAGGER_SECONDS = 1.25
RAMP_INTERVAL_SEC = 10.0
RAM_EFFICIENCY_MAX_WORKERS = 8
SCALE_DOWN_COOLDOWN_SEC = 12.0
SCALE_UP_COOLDOWN_SEC = 8.0

BuildKwargsFn = Callable[[int, Queue, Any, dict], dict]
DrainFn = Callable[[dict, Queue, Callable[[dict], None]], bool]
FinishFn = Callable[[dict, Callable[[dict], None]], None]


def is_sluggish(mem: dict, prev_chrome_mb: float | None) -> bool:
    if not mem or not mem.get("ok"):
        return False
    pct = int(mem.get("system_percent") or 0)
    chrome = float(mem.get("chrome_mb") or 0)
    if pct >= 85:
        return True
    if pct >= 78:
        return True
    if prev_chrome_mb is not None and (chrome - prev_chrome_mb) >= 1200:
        return True
    return False


def is_smooth(mem: dict) -> bool:
    if not mem or not mem.get("ok"):
        return False
    return int(mem.get("system_percent") or 0) <= 70


def validate_worker_mode(job: dict) -> str | None:
    mode = str(job.get("worker_mode") or "manual").strip().lower()
    if mode not in ("manual", "ram_efficiency"):
        return "worker_mode must be manual or ram_efficiency."
    return None


def alive_slots(st: dict) -> list[dict]:
    return [s for s in st.get("worker_slots") or [] if s["process"].is_alive()]


def init_ram_state(
    *,
    items: list,
    max_workers: int,
    output_dir: str,
    output_filename: str,
    runs_dir,
    config_path: str,
    headless: bool,
    step_delay: float,
    send_sms: bool = True,
    send_email: bool = True,
    email_to_extra: str | None = None,
    message: str = "",
    extra: dict | None = None,
) -> dict[str, Any]:
    stop_event = Event()
    job_queue: Queue = Queue()
    for item in items:
        job_queue.put(item)
    mem0 = get_memory_stats()
    st: dict[str, Any] = {
        "mode": "ram_efficiency",
        "processes": [],
        "worker_slots": [],
        "next_worker_id": 1,
        "max_workers": max_workers,
        "job_queue": job_queue,
        "stop_event": stop_event,
        "user_stop": False,
        "results": [],
        "total_jobs": len(items),
        "raw_input_count": len(items),
        "output_dir": output_dir,
        "output_filename": output_filename,
        "runs_dir": runs_dir,
        "config_path": config_path,
        "headless": headless,
        "step_delay": step_delay,
        "send_sms": bool(send_sms),
        "send_email": bool(send_email),
        "email_to_extra": email_to_extra,
        "state": "running",
        "message": message,
        "prev_chrome_mb": float(mem0.get("chrome_mb") or 0) if mem0.get("ok") else None,
        "last_scale_down": 0.0,
        "last_scale_up": 0.0,
        "high_ram_streak": 0,
        "finishing": False,
        "spawn_count": 0,
        "max_spawns": max(max_workers * 3, len(items) + 2),
        "started_at": time.monotonic(),
        "notify_workers": max_workers,
        "_mem0": mem0,
    }
    if extra:
        st.update(extra)
    return st


def start_worker_count(st: dict) -> int:
    mem0 = st.get("_mem0") or get_memory_stats()
    max_workers = int(st.get("max_workers") or 1)
    return 1 if is_sluggish(mem0, None) else min(2, max_workers)


def spawn_queue_worker(
    st: dict,
    source_dir: str,
    raw_events: Queue,
    build_kwargs: BuildKwargsFn,
) -> dict | None:
    if not st or st["stop_event"].is_set() or st.get("finishing"):
        return None
    if qs.results_complete(st) or qs.jobs_complete(st):
        st["finishing"] = True
        return None
    if int(st.get("spawn_count") or 0) >= int(st.get("max_spawns") or 12):
        return None
    alive = sum(1 for s in st["worker_slots"] if s["process"].is_alive())
    if alive >= st["max_workers"]:
        return None

    wid = st["next_worker_id"]
    st["next_worker_id"] = wid + 1
    st["spawn_count"] = int(st.get("spawn_count") or 0) + 1
    retire_event = Event()
    worker_kwargs = build_kwargs(wid, st["job_queue"], retire_event, st)
    worker_kwargs.setdefault("worker_id", wid)
    worker_kwargs.setdefault("job_queue", st["job_queue"])
    worker_kwargs.setdefault("event_queue", raw_events)
    worker_kwargs.setdefault("total_jobs", int(st.get("total_jobs") or 0))
    worker_kwargs.setdefault("stop_event", st["stop_event"])
    worker_kwargs.setdefault("retire_event", retire_event)
    p = Process(target=run_worker, args=(str(source_dir), worker_kwargs), daemon=True)
    p.start()
    slot = {"worker_id": wid, "process": p, "retire_event": retire_event}
    st["worker_slots"].append(slot)
    st["processes"].append(p)
    return slot


def autoscale_tick(
    st: dict,
    source_dir: str,
    raw_events: Queue,
    build_kwargs: BuildKwargsFn,
    emit: Callable[[dict], None],
) -> None:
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
    floor = 1 if st["total_jobs"] <= 1 else 2
    floor = min(floor, st["max_workers"])
    now = time.monotonic()
    if st.get("finishing"):
        return
    work_left = qs.work_remaining(st)
    if not work_left:
        st["finishing"] = True
        return

    if sluggish and n > floor and (now - float(st.get("last_scale_down") or 0)) >= SCALE_DOWN_COOLDOWN_SEC:
        for slot in alive:
            if not slot["retire_event"].is_set():
                slot["retire_event"].set()
                st["last_scale_down"] = now
                emit(
                    {
                        "type": "log",
                        "message": (
                            f"RAM Efficiency: workers {n} → {n - 1} "
                            f"(high RAM {mem.get('system_percent', '?')}%)"
                        ),
                    }
                )
                break
    elif (
        not sluggish
        and is_smooth(mem)
        and work_left
        and n < st["max_workers"]
        and (now - float(st.get("last_scale_up") or 0)) >= SCALE_UP_COOLDOWN_SEC
        and (now - float(st.get("last_scale_down") or 0)) >= SCALE_DOWN_COOLDOWN_SEC
    ):
        spawned = spawn_queue_worker(st, source_dir, raw_events, build_kwargs)
        if spawned:
            st["last_scale_up"] = now
            emit(
                {
                    "type": "log",
                    "message": (
                        f"RAM Efficiency: workers {n} → {n + 1} "
                        f"(maximizing toward {st['max_workers']})"
                    ),
                }
            )

    if chrome is not None:
        st["prev_chrome_mb"] = chrome


def supervise_ram_efficiency(
    *,
    st: dict,
    bot_id: str,
    job_id: str,
    source_dir: str,
    raw_events: Queue,
    event_queue,
    build_kwargs: BuildKwargsFn,
    drain_once: DrainFn,
    finish: FinishFn,
    before_finish: Callable[[], bool] | None = None,
) -> None:
    def emit(evt: dict) -> None:
        evt["bot_id"] = bot_id
        evt["job_id"] = job_id
        event_queue.put(evt)

    started_evt: dict = {"type": "started", "message": st["message"]}
    initial = st.get("initial_counters")
    if initial:
        started_evt["counters"] = initial
    emit(started_evt)
    for line in st.get("csv_date_preview") or []:
        emit({"type": "log", "message": line})
    csv_path = st.get("csv_path")
    csv_snapshot = st.get("csv_snapshot")
    if csv_path:
        emit({"type": "log", "message": f"Input CSV: {csv_path}"})
    if csv_snapshot:
        emit({"type": "log", "message": f"CSV snapshot (audit): {csv_snapshot}"})
    emit(
        {
            "type": "log",
            "message": (
                f"RAM Efficiency (experimental): maximizing workers up to "
                f"{st['max_workers']} based on live RAM."
            ),
        }
    )

    last_ramp = time.monotonic()
    while True:
        wind_down_started = 0.0
        while True:
            drain_once(st, raw_events, emit)
            alive = alive_slots(st)
            work_left = qs.work_remaining(st)

            if st["stop_event"].is_set():
                qs.flush_job_queue(st)
                qs.force_terminate_workers(st)
                break

            if not work_left:
                if not st.get("finishing"):
                    st["finishing"] = True
                    wind_down_started = time.monotonic()
                    runs_dir = st.get("runs_dir")
                    if runs_dir:
                        try:
                            Path(runs_dir).mkdir(parents=True, exist_ok=True)
                            (Path(runs_dir) / "job_complete.flag").write_text("1", encoding="utf-8")
                        except OSError:
                            pass
                    flushed = qs.flush_job_queue(st)
                    if flushed:
                        emit(
                            {
                                "type": "log",
                                "message": (
                                    f"Discarded {flushed} leftover queue item(s) — job complete."
                                ),
                            }
                        )
                    emit(
                        {
                            "type": "log",
                            "message": (
                                f"RAM Efficiency: {int(st.get('queue_items_completed') or 0)}/"
                                f"{st['total_jobs']} done — "
                                "closing workers (no more Chrome launches)."
                            ),
                        }
                    )
                    for slot in alive:
                        if not slot["retire_event"].is_set():
                            slot["retire_event"].set()
                    for _ in range(len(alive) + 4):
                        try:
                            st["job_queue"].put(None)
                        except Exception:
                            pass
                if not alive:
                    break
                if wind_down_started and (time.monotonic() - wind_down_started) > 20:
                    emit(
                        {
                            "type": "log",
                            "message": "RAM Efficiency: force-closing leftover workers.",
                        }
                    )
                    for p in st.get("processes") or []:
                        if p.is_alive():
                            try:
                                p.terminate()
                            except Exception:
                                pass
                    break
                time.sleep(0.25)
                continue

            if work_left and not alive and not st.get("finishing"):
                if qs.results_complete(st) or qs.jobs_complete(st):
                    st["finishing"] = True
                    break
                spawned = spawn_queue_worker(st, source_dir, raw_events, build_kwargs)
                if spawned:
                    emit(
                        {
                            "type": "log",
                            "message": "RAM Efficiency: no workers alive with work left — respawning once.",
                        }
                    )
                else:
                    emit(
                        {
                            "type": "log",
                            "message": (
                                "RAM Efficiency: direct respawn failed — trying rescue wave."
                            ),
                        }
                    )
                    rescued = qs.try_spawn_rescue_wave(
                        st,
                        lambda _wid: spawn_queue_worker(
                            st, source_dir, raw_events, build_kwargs
                        ),
                        emit=emit,
                    )
                    if not rescued:
                        emit(
                            {
                                "type": "log",
                                "message": (
                                    "RAM Efficiency: rescue wave unavailable — "
                                    "will retry on next poll."
                                ),
                            }
                        )
                last_ramp = time.monotonic()
                time.sleep(0.5)
                continue

            now = time.monotonic()
            if work_left and not st.get("finishing") and (now - last_ramp) >= RAMP_INTERVAL_SEC:
                last_ramp = now
                autoscale_tick(st, source_dir, raw_events, build_kwargs, emit)

            time.sleep(0.25)

        wind_down_sec = 2.0 if qs.user_requested_stop(st) or st["stop_event"].is_set() else 15.0
        deadline = time.monotonic() + wind_down_sec
        while any(p.is_alive() for p in st["processes"]) and time.monotonic() < deadline:
            drain_once(st, raw_events, emit)
            time.sleep(0.2)
        leftover = sum(1 for p in st.get("processes") or [] if p.is_alive())
        if leftover:
            emit(
                {
                    "type": "log",
                    "message": (
                        f"RAM Efficiency: {leftover} worker(s) still alive after wind-down — "
                        "calling finish (Twilio + Chrome cleanup)."
                    ),
                }
            )
            qs.force_terminate_workers(st)
        drain_once(st, raw_events, emit)
        if before_finish and before_finish():
            last_ramp = time.monotonic()
            continue
        break

    finish(st, emit)


def start_ram_job(
    *,
    jobs: dict[str, dict],
    job_id: str,
    st: dict,
    bot_id: str,
    source_dir: str,
    event_queue,
    build_kwargs: BuildKwargsFn,
    drain_once: DrainFn,
    finish: FinishFn,
    before_finish: Callable[[], bool] | None = None,
    stagger: float = STAGGER_SECONDS,
) -> str:
    """Register state, spawn initial workers, start supervisor thread."""
    raw_events: Queue = Queue()
    st["_raw_events"] = raw_events
    jobs[job_id] = st
    start_n = start_worker_count(st)
    for i in range(start_n):
        spawn_queue_worker(st, source_dir, raw_events, build_kwargs)
        if i < start_n - 1:
            time.sleep(stagger)
    threading.Thread(
        target=supervise_ram_efficiency,
        kwargs={
            "st": st,
            "bot_id": bot_id,
            "job_id": job_id,
            "source_dir": source_dir,
            "raw_events": raw_events,
            "event_queue": event_queue,
            "build_kwargs": build_kwargs,
            "drain_once": drain_once,
            "finish": finish,
            "before_finish": before_finish,
        },
        daemon=True,
    ).start()
    return job_id


def ram_worker_counters(st: dict, base: dict) -> dict:
    """Merge Workers / Workers Max into counter dict when in RAM mode."""
    out = dict(base)
    if st.get("mode") == "ram_efficiency":
        out["Workers"] = len(alive_slots(st))
        out["Workers Max"] = st.get("max_workers", 0)
    return out
