"""Tests for shared queue wind-down helpers."""

from __future__ import annotations

import time
from pathlib import Path
from tempfile import TemporaryDirectory

from command_center import queue_supervision as qs


def test_should_start_finishing_when_results_complete():
    st = {"total_jobs": 3, "results": [{}, {}, {}]}
    assert qs.should_start_finishing(st) is True


def test_should_not_finish_when_already_finishing():
    st = {"total_jobs": 2, "results": [{}, {}], "finishing": True}
    assert qs.should_start_finishing(st) is False


def test_jobs_complete_via_queue_counter():
    st = {"total_jobs": 5, "queue_items_completed": 5}
    assert qs.should_start_finishing(st) is True


def test_disk_quotes_complete_for_analysis_run():
    with TemporaryDirectory() as tmp:
        runs = Path(tmp)
        (runs / qs.COMPLETED_QUOTES_FILENAME).write_text(
            "\n".join(str(i) for i in range(1, 4)),
            encoding="utf-8",
        )
        st = {
            "total_jobs": 3,
            "queue_items_completed": 1,
            "results": [{}],
            "runs_dir": str(runs),
            "run_analysis": True,
        }
        assert qs.disk_quotes_complete(st) is True
        assert qs.should_start_finishing(st) is True


def test_results_complete_when_all_rows_done():
    st = {"total_jobs": 4, "results": [{}, {}, {}, {}]}
    assert qs.results_complete(st) is True
    assert qs.work_remaining(st) is False


def test_work_remaining_until_results_complete():
    st = {"total_jobs": 3, "results": [{}, {}], "queue_items_completed": 0}
    assert qs.work_remaining(st) is True
    st["results"].append({})
    assert qs.work_remaining(st) is False


def test_signal_writes_job_complete_flag():
    with TemporaryDirectory() as raw:
        tmp_path = Path(raw)
        st = {
            "total_jobs": 1,
            "results": [{}],
            "processes": [],
            "runs_dir": tmp_path,
        }
        qs.signal_task_queue_workers_done(st)
        assert st.get("finishing") is True
        assert (tmp_path / "job_complete.flag").read_text(encoding="utf-8") == "1"


def test_start_transient_retry_pass_requeues_errors():
    from multiprocessing import Queue

    job_queue: Queue = Queue()
    st = {
        "total_jobs": 2,
        "queue_items_completed": 2,
        "results": [
            {"loan_id": "100", "status": "success", "message": "ok"},
            {
                "loan_id": "200",
                "status": "error",
                "message": "Timed out waiting for page element: foo",
            },
        ],
        "item_by_id": {
            "100": {"loan_id": "100", "amount": "10"},
            "200": {"loan_id": "200", "amount": "20"},
        },
        "_supervision_id_keys": ("loan_id",),
        "job_queue": job_queue,
        "finishing": True,
        "processes": [],
    }

    def should_retry(msg: str) -> bool:
        return "timed out waiting for page element" in msg.lower()

    spawned = []

    def spawn_workers(count: int) -> int:
        spawned.append(count)
        return count

    assert qs.start_transient_retry_pass(
        st,
        should_retry_message=should_retry,
        result_id_keys=("loan_id",),
        spawn_workers=spawn_workers,
    )
    assert st.get("retry_pass_done") is True
    assert st.get("finishing") is False
    assert len(st["results"]) == 1
    assert st["results"][0]["loan_id"] == "100"
    assert st["queue_items_completed"] == 1
    assert spawned == [1]
    assert job_queue.qsize() == 1


def test_start_transient_retry_pass_skips_permanent_errors():
    from multiprocessing import Queue

    job_queue: Queue = Queue()
    st = {
        "total_jobs": 1,
        "queue_items_completed": 1,
        "results": [
            {
                "loan_id": "200",
                "status": "error",
                "message": "Take payment not available on this loan",
            },
        ],
        "item_by_id": {"200": {"loan_id": "200", "amount": "20"}},
        "_supervision_id_keys": ("loan_id",),
        "job_queue": job_queue,
        "finishing": True,
        "processes": [],
    }

    assert not qs.start_transient_retry_pass(
        st,
        should_retry_message=lambda msg: "take payment" not in msg.lower(),
        result_id_keys=("loan_id",),
    )
    assert len(st["results"]) == 1


def test_user_stop_flushes_pending_queue():
    from multiprocessing import Event, Queue

    q = Queue()
    q.put({"quote_id": "1"})
    q.put({"quote_id": "2"})
    st = {"stop_event": Event(), "user_stop": False, "job_queue": q}
    qs.mark_user_stop(st)
    assert qs.user_requested_stop(st) is True
    assert st["_stop_queue_flushed"] == 2
    try:
        q.get_nowait()
        raise AssertionError("queue should be empty after Stop flush")
    except Exception:
        pass


def test_user_stop_distinct_from_wind_down_stop_event():
    from multiprocessing import Event

    stop_event = Event()
    st = {"stop_event": stop_event, "user_stop": False}
    qs.signal_task_queue_workers_done(st)
    assert stop_event.is_set()  # workers stop taking new work
    assert qs.user_requested_stop(st) is False  # wind-down is not a user Stop
    assert st.get("finishing") is True

    st2 = {"stop_event": Event(), "user_stop": False}
    qs.mark_user_stop(st2)
    assert qs.user_requested_stop(st2) is True
    assert st2["stop_event"].is_set()


def test_progress_stall_when_results_incomplete():
    class _Alive:
        def is_alive(self) -> bool:
            return True

    st = {
        "total_jobs": 5,
        "results": [{}, {}],
        "processes": [_Alive()],
    }
    assert qs.should_force_progress_stall_finish(
        st, last_result_at=0.0, progress_stall_after_sec=0.0
    )
    st["results"] = [{}, {}, {}, {}, {}]
    assert not qs.should_force_progress_stall_finish(
        st, last_result_at=0.0, progress_stall_after_sec=0.0
    )


def test_progress_stall_honors_worker_activity():
    class _Alive:
        def is_alive(self) -> bool:
            return True

    st = {
        "total_jobs": 100,
        "results": [{}],
        "processes": [_Alive()],
        "last_worker_activity_at": time.monotonic(),
    }
    assert not qs.should_force_progress_stall_finish(
        st, last_result_at=0.0, progress_stall_after_sec=90.0
    )


def test_pending_job_count_from_results():
    st = {"total_jobs": 27, "results": [{}, {}, {}, {}], "queue_items_completed": 4}
    assert qs.pending_job_count(st) == 23


def test_pending_job_count_uses_completed_counter_when_higher():
    st = {"total_jobs": 10, "results": [{}], "queue_items_completed": 7}
    assert qs.pending_job_count(st) == 3


def test_try_spawn_rescue_wave_when_qsize_zero_but_pending():
    from multiprocessing import Queue

    class _BrokenQueue:
        def qsize(self) -> int:
            return 0

    st = {
        "total_jobs": 27,
        "results": [{}, {}, {}, {}],
        "queue_items_completed": 4,
        "run_worker_target": 4,
        "drain_waves": 0,
        "job_queue": _BrokenQueue(),
        "worker_in_flight": {"1": "", "2": ""},
        "processes": [],
    }
    spawned: list[int] = []

    def spawn_fn(index: int) -> None:
        spawned.append(index)

    assert qs.try_spawn_rescue_wave(st, spawn_fn) is True
    assert spawned == [1, 2, 3, 4]
    assert st["drain_waves"] == 1


def test_dedupe_composite_same_quote_different_dates():
    rows = [
        {"quote_id": "12345", "payment_date_normalized": "12/23/2026", "amount": "65"},
        {"quote_id": "12345", "payment_date_normalized": "01/23/2026", "amount": "65"},
    ]
    out = qs.dedupe_items(
        rows,
        ("quote_id",),
        composite_fields=("quote_id", "payment_date_normalized"),
    )
    assert len(out) == 2


def test_dedupe_composite_same_quote_same_date():
    rows = [
        {"quote_id": "12345", "payment_date_normalized": "12/23/2026", "amount": "65"},
        {"quote_id": "12345", "payment_date_normalized": "12/23/2026", "amount": "70"},
    ]
    out = qs.dedupe_items(
        rows,
        ("quote_id",),
        composite_fields=("quote_id", "payment_date_normalized"),
    )
    assert len(out) == 1


def test_work_remaining_with_pending_despite_empty_queue():
    st = {
        "total_jobs": 27,
        "results": [{}, {}, {}, {}],
        "queue_items_completed": 4,
    }
    assert qs.pending_job_count(st) == 23
    assert qs.work_remaining(st) is True


def test_rescue_skipped_when_disk_quotes_complete():
    with TemporaryDirectory() as tmp:
        runs = Path(tmp)
        (runs / qs.COMPLETED_QUOTES_FILENAME).write_text("1\n2\n3\n", encoding="utf-8")
        st = {
            "total_jobs": 3,
            "results": [{}],
            "queue_items_completed": 1,
            "runs_dir": str(runs),
            "run_analysis": True,
            "run_worker_target": 2,
        }
        spawned = []
        assert qs.try_spawn_rescue_wave(st, lambda wid: spawned.append(wid)) is False
        assert spawned == []


def test_supervise_calls_finish_after_workers_exit():
    finished = []
    st = {
        "total_jobs": 2,
        "results": [{}, {}],
        "processes": [],
    }
    qs.supervise_with_winddown(
        st,
        drain_once=lambda: None,
        finish=lambda: finished.append("done"),
        force_after_sec=1.0,
        poll_sleep=0.0,
        progress_stall_after_sec=0,
    )
    assert finished == ["done"]


if __name__ == "__main__":
    test_should_start_finishing_when_results_complete()
    test_should_not_finish_when_already_finishing()
    test_jobs_complete_via_queue_counter()
    test_results_complete_when_all_rows_done()
    test_work_remaining_until_results_complete()
    test_signal_writes_job_complete_flag()
    test_start_transient_retry_pass_requeues_errors()
    test_start_transient_retry_pass_skips_permanent_errors()
    test_user_stop_flushes_pending_queue()
    test_user_stop_distinct_from_wind_down_stop_event()
    test_progress_stall_when_results_incomplete()
    test_progress_stall_honors_worker_activity()
    test_pending_job_count_from_results()
    test_pending_job_count_uses_completed_counter_when_higher()
    test_try_spawn_rescue_wave_when_qsize_zero_but_pending()
    test_work_remaining_with_pending_despite_empty_queue()
    test_dedupe_composite_same_quote_different_dates()
    test_dedupe_composite_same_quote_same_date()
    test_rescue_skipped_when_disk_quotes_complete()
    test_supervise_calls_finish_after_workers_exit()
    print("queue_supervision OK")
