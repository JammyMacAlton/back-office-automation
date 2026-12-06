"""2026-10-27 idea 4: CRM outage brake - several workers timing out together pauses every worker. Temp folders, no browser."""
from __future__ import annotations

import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
for p in (str(_HERE), str(_HERE.parents[2])):
    if p not in sys.path:
        sys.path.insert(0, p)

import worker  # noqa: E402


class BrakeRule(unittest.TestCase):
    def test_three_timeouts_from_two_workers_in_a_minute_brakes(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker.record_timeout(tmp, 1, now=1000)
            worker.record_timeout(tmp, 2, now=1010)
            self.assertEqual(worker.brake_until(tmp, now=1011)[0], 0.0)          # only 2 so far
            worker.record_timeout(tmp, 3, now=1020)
            until, n, w = worker.brake_until(tmp, now=1021)
            self.assertEqual((until, n, w), (1020 + worker.BRAKE_PAUSE_S, 3, 3))
            self.assertEqual(worker.brake_until(tmp, now=1020 + worker.BRAKE_PAUSE_S + 1)[0], 0.0)   # released afterwards

    def test_one_worker_alone_never_brakes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for t in (1000, 1005, 1010, 1015):
                worker.record_timeout(tmp, 7, now=t)
            self.assertEqual(worker.brake_until(tmp, now=1016)[0], 0.0)

    def test_spread_out_timeouts_never_brake(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker.record_timeout(tmp, 1, now=1000)
            worker.record_timeout(tmp, 2, now=1070)
            worker.record_timeout(tmp, 3, now=1140)
            self.assertEqual(worker.brake_until(tmp, now=1141)[0], 0.0)

    def test_broken_files_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "outage_brake").mkdir()
            (Path(tmp) / "outage_brake" / "worker_1.txt").write_text("garbage", encoding="utf-8")
            self.assertEqual(worker.brake_until(tmp, now=1000)[0], 0.0)


class WorkerPauses(unittest.TestCase):
    def test_worker_holds_its_next_row_while_the_brake_is_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            for w in (2, 3, 4):
                worker.record_timeout(tmp, w, now=now)
            jq, eq, stop = queue.Queue(), queue.Queue(), threading.Event()
            jq.put({"quote_id": "1", "policy_no": "P", "amount": "8.88"})
            started = []

            def fake_auth(driver, row, **k):
                started.append(time.time())
                return {"quote_id": row["quote_id"], "status": "declined", "message": "DECLINED"}

            def finish():
                while True:
                    e = eq.get(timeout=20)
                    if e.get("type") == "result":
                        break
                jq.put(None)
            with mock.patch.object(worker, "load_config", lambda p: ("u", "p")), \
                    mock.patch.object(worker, "create_driver", lambda **k: mock.MagicMock()), \
                    mock.patch.object(worker, "login", lambda *a, **k: None), \
                    mock.patch.object(worker, "authorize_payment", fake_auth), \
                    mock.patch.object(worker, "step_delay", lambda *a, **k: None), \
                    mock.patch.object(worker, "safe_quit", lambda d, **k: "clean"), \
                    mock.patch.object(worker, "BRAKE_PAUSE_S", 1.0):
                t = threading.Thread(target=finish, daemon=True)
                t.start()
                worker.queue_auth_worker(1, jq, "cfg", True, tmp, eq, stop)
                t.join(5)
            import logging
            for h in list(logging.getLogger("worker.1").handlers):
                h.close()
                logging.getLogger("worker.1").removeHandler(h)
            self.assertEqual(len(started), 1)
            self.assertGreaterEqual(started[0] - now, 0.9)        # it waited for the brake before working the row


class BrakeVsStallWatchdog(unittest.TestCase):
    """2026-12-05: a brake pause longer than the progress-stall watchdog must not end the run (12/05: 295 rows lost)."""

    def _run(self, heartbeat_every):
        from command_center import framework_bot_adapter as F
        from command_center import queue_supervision as qs

        class FakeAdapter:
            _result_id = staticmethod(lambda r: str(r.get("quote_id") or ""))
            _core = mock.MagicMock()

            def _write_results_export_options(self, st):
                return {}

            def _counters(self, st):
                return {}

        with tempfile.TemporaryDirectory() as tmp:
            now = time.time()
            for w in (2, 3, 4):
                worker.record_timeout(tmp, w, now=now)
            jq, eq, stop = queue.Queue(), queue.Queue(), threading.Event()
            jq.put({"quote_id": "1", "policy_no": "P", "amount": "8.88"})
            jq.put(None)
            alive = mock.MagicMock()
            alive.is_alive.return_value = True
            st = {"results": [], "total_jobs": 1, "processes": [alive], "output_dir": tmp, "output_filename": "x.csv"}
            last_result_at = time.monotonic()
            fired = []

            def fake_auth(driver, row, **k):
                return {"quote_id": row["quote_id"], "status": "declined", "message": "DECLINED"}

            with mock.patch.object(worker, "load_config", lambda p: ("u", "p")), \
                    mock.patch.object(worker, "create_driver", lambda **k: mock.MagicMock()), \
                    mock.patch.object(worker, "login", lambda *a, **k: None), \
                    mock.patch.object(worker, "authorize_payment", fake_auth), \
                    mock.patch.object(worker, "step_delay", lambda *a, **k: None), \
                    mock.patch.object(worker, "safe_quit", lambda d, **k: "clean"), \
                    mock.patch.object(worker, "BRAKE_PAUSE_S", 2.0), \
                    mock.patch.object(worker, "HEARTBEAT_EVERY_S", heartbeat_every), \
                    mock.patch.object(F, "write_results_with_retry", lambda *a, **k: None):
                t = threading.Thread(target=worker.queue_auth_worker, args=(1, jq, "cfg", True, tmp, eq, stop), daemon=True)
                t.start()
                # the supervisor side: real event handling + the real stall rule, with a 0.6 s stall limit
                while t.is_alive() and not st["results"]:
                    try:
                        ev = eq.get(timeout=0.05)
                    except queue.Empty:
                        ev = None
                    if ev and ev.get("type") == "progress":      # the real handler sets the stall clock
                        F.FrameworkBotAdapter._handle_raw(FakeAdapter(), st, ev, lambda e: None)
                    elif ev and ev.get("type") == "result":
                        st["results"].append(ev["result"])
                    if qs.should_force_progress_stall_finish(st, last_result_at=last_result_at,
                                                             progress_stall_after_sec=0.6):
                        fired.append(time.monotonic())
                        stop.set()      # what the wind-down does: the row is never attempted
                t.join(10)
                import logging
                for h in list(logging.getLogger("worker.1").handlers):
                    h.close()
                    logging.getLogger("worker.1").removeHandler(h)
            return fired, st["results"]

    def test_heartbeat_keeps_the_run_alive_through_the_pause(self):
        fired, results = self._run(heartbeat_every=0.2)
        self.assertEqual(fired, [])
        self.assertEqual([r.get("quote_id") for r in results], ["1"])

    def test_without_heartbeat_the_watchdog_kills_the_run(self):   # proves the test reproduces 12/05
        fired, results = self._run(heartbeat_every=999)
        self.assertTrue(fired)
        self.assertEqual(results, [])


if __name__ == "__main__":
    unittest.main()
