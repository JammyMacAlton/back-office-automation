"""2026-12-05: a run wind-down must never drop a row whose Authorize was already clicked.

12/05 Auth Inhouse: four rows had Authorize clicked, then the progress-stall wind-down set the
shared stop_event, the result read raised StopRequested and the rows were never recorded (possible charges with
no result). Now: a stop that arrives BEFORE the click ends the row with nothing submitted; AFTER the click only an
explicit user Stop (user_stop.flag) ends the read, and then the row is recorded as Not Confirmed.
No browser - fake driver, same helpers as test_no_second_authorize_20261109.py.
"""

import threading
import unittest
from unittest import mock

import auth_core
from test_no_second_authorize_20261109 import Browser, FakeEC, FakeWait, _fill_patches

DECLINED_ROW = [{"Date": "12/05/2026", "Type": "Finance Payment", "Amount": "$10.00",
                 "Status": "Declined", "Payment Method": "Credit Card", "AccountNumLast4": "1111"}]


def _fill(browser, stop_event):
    patches = _fill_patches(browser)
    for p in patches:
        p.start()
    try:
        return auth_core._fill_and_submit_payment_dialog(
            mock.MagicMock(), FakeWait(), "10.00", "Finance Payment", "Credit Card",
            1, "POL-0001", mock.MagicMock(), stop_event=stop_event,
        )
    finally:
        for p in reversed(patches):
            p.stop()


class StopBeforeTheClick(unittest.TestCase):
    def test_stop_during_the_fill_never_clicks_authorize(self):
        b, stop = Browser(), threading.Event()
        stop.set()
        with self.assertRaises(auth_core.StopRequested):
            _fill(b, stop)
        self.assertEqual(b.clicks, 0)

    def test_no_stop_clicks_once_as_before(self):
        b = Browser()
        self.assertEqual(_fill(b, threading.Event()), (True, "", ""))
        self.assertEqual(b.clicks, 1)


class ResultReadAfterTheClick(unittest.TestCase):
    """The real _poll_authorization_result, grid already showing the new Declined row."""

    def _poll(self, stop):
        beats = []
        patches = [
            mock.patch.object(auth_core, "EC", FakeEC),
            mock.patch.object(auth_core, "WebDriverWait", FakeWait),
            mock.patch.object(auth_core, "dynamic_pause", auth_core.dynamic_pause),
            mock.patch.object(auth_core, "_page_is_settled", lambda d: True),
            mock.patch.object(auth_core, "fetch_table_rows", lambda d: list(DECLINED_ROW)),
        ]
        for p in patches:
            p.start()
        try:
            out = auth_core._poll_authorization_result(
                mock.MagicMock(), FakeWait(), [], 0, "10.00", 8, mock.MagicMock(), stop,
                heartbeat=lambda: beats.append(1),
            )
        finally:
            for p in reversed(patches):
                p.stop()
        return out, beats

    def test_old_behaviour_wind_down_stop_drops_the_read(self):   # what happened on 12/05
        stop = threading.Event()
        stop.set()
        with self.assertRaises(auth_core.StopRequested):
            self._poll(stop)

    def test_wind_down_is_ignored_after_the_click(self):
        out, beats = self._poll(auth_core._UserStopOnly(lambda: False))
        self.assertEqual(out, "Declined")
        self.assertEqual(len(beats), 1)

    def test_user_stop_still_ends_the_read(self):
        with self.assertRaises(auth_core.StopRequested):
            self._poll(auth_core._UserStopOnly(lambda: True))

    def test_unreadable_flag_is_not_a_stop(self):
        def broken():
            raise OSError("share offline")
        out, _ = self._poll(auth_core._UserStopOnly(broken))
        self.assertEqual(out, "Declined")


class AuthorizePaymentEndToEnd(unittest.TestCase):
    """authorize_payment with the page steps faked: the wind-down arrives the moment Authorize is clicked."""

    def _run(self, user_flag):
        stop = threading.Event()
        calls = {"poll_stop": None}

        def fake_fill(*a, **k):
            stop.set()             # wind-down / Stop lands right after the click (12/05: 1-3 s later)
            return True, "", ""

        def fake_poll(driver, wait, old, n, amount, wid, logger, poll_stop, heartbeat=None):
            calls["poll_stop"] = poll_stop
            for _ in range(3):
                if poll_stop is not None and poll_stop.is_set():
                    raise auth_core.StopRequested("Stop requested")
                if heartbeat:
                    heartbeat()
            return "Declined"

        beats = []
        patches = [
            # The real limit is a private value (0 in this public copy = fail closed); the test supplies its own.
            mock.patch.object(auth_core, "AUTH_AMOUNT_CEILING", 1000.0),
            mock.patch.object(auth_core, "wait_for", lambda d, *a, **k: FakeWait()),
            mock.patch.object(auth_core, "EC", FakeEC),
            mock.patch.object(auth_core, "is_driver_alive", lambda d: True),
            mock.patch.object(auth_core, "open_policy", lambda *a, **k: None),
            mock.patch.object(auth_core, "open_financing_tab_for_payment_source", lambda *a, **k: None),
            mock.patch.object(auth_core, "read_finance_payment_method",
                              lambda d: {"text": "Visa ....1111", "value": "100002"}),
            mock.patch.object(auth_core, "collect_cc_methods_readonly", lambda *a, **k: []),
            mock.patch.object(auth_core, "open_payments_tab_legacy", lambda *a, **k: None),
            mock.patch.object(auth_core, "fetch_table_rows", lambda d: []),
            mock.patch.object(auth_core, "scan_payment_action", lambda *a, **k: ("add", None)),
            mock.patch.object(auth_core, "_fill_and_submit_payment_dialog", fake_fill),
            mock.patch.object(auth_core, "_poll_authorization_result", fake_poll),
            mock.patch.object(auth_core, "restore_finance_payment_method",
                              lambda *a, **k: (True, "Payment Source unchanged (Visa ....1111)")),
        ]
        for p in patches:
            p.start()
        try:
            res = auth_core.authorize_payment(
                mock.MagicMock(), {"quote_id": "900101", "policy_no": "POL-0001", "amount": "10.00"},
                worker_id=8, logger=mock.MagicMock(), stop_event=stop,
                user_stopped=lambda: user_flag, heartbeat=lambda: beats.append(1),
            )
        finally:
            for p in reversed(patches):
                p.stop()
        return res, calls, beats

    def test_wind_down_after_click_still_records_the_result(self):
        res, calls, beats = self._run(user_flag=False)
        self.assertEqual(res["status"], "declined")
        self.assertIsInstance(calls["poll_stop"], auth_core._UserStopOnly)
        self.assertEqual(len(beats), 3)

    def test_user_stop_after_click_is_recorded_as_not_confirmed(self):
        res, _, _ = self._run(user_flag=True)
        self.assertEqual(res["status"], "not_confirmed")
        self.assertEqual(res["quote_id"], "900101")
        self.assertIn("Check this payment in PrivateCompany1", res["message"])


if __name__ == "__main__":
    unittest.main()
