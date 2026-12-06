"""2026-11-09 (A4): Authorize is clicked at most once per row unless the click never reached PrivateCompany1.

Fake browser: every wait.until(locator) returns an element named after its XPath, and
ActionChains counts clicks on btnProcess (the Authorize button).
"""

import unittest
from unittest import mock

from selenium.common.exceptions import ElementClickInterceptedException, WebDriverException

import auth_core

AUTHORIZE_XPATH = "//input[@name='btnProcess']"


class FakeEl(mock.MagicMock):
    pass


def _el(xpath):
    el = FakeEl()
    el.xpath = xpath
    el.get_attribute.return_value = "x"
    return el


class FakeEC:
    @staticmethod
    def element_to_be_clickable(loc):
        return loc

    presence_of_element_located = element_to_be_clickable
    presence_of_all_elements_located = element_to_be_clickable
    visibility_of_element_located = element_to_be_clickable


class FakeWait:
    def __init__(self, *a, **k):
        pass

    def until(self, loc):
        return _el(loc[1] if isinstance(loc, tuple) else str(loc))


class Browser:
    """Shared state for one test: counts Authorize clicks, can fail on chosen clicks."""

    def __init__(self, fail_clicks=None, fail_after_click=False):
        self.clicks = 0
        self.fail_clicks = dict(fail_clicks or {})   # click number -> exception
        self.fail_after_click = fail_after_click

    def action_chains(self, driver):
        browser = self

        class Chain:
            def __init__(self):
                self.target = None

            def move_to_element(self, el):
                self.target = el
                return self

            def click(self):
                return self

            def perform(self):
                if getattr(self.target, "xpath", "") == AUTHORIZE_XPATH:
                    browser.clicks += 1
                    exc = browser.fail_clicks.get(browser.clicks)
                    if exc:
                        raise exc

        return Chain()

    def loader_wait(self, driver, *a, **k):
        if self.fail_after_click and self.clicks:
            raise WebDriverException("stale after click")


def _fill_patches(browser):
    opts = [{"value": "100001", "text": "Visa ....1111"}]
    return [
        mock.patch.object(auth_core, "EC", FakeEC),
        mock.patch.object(auth_core, "ActionChains", browser.action_chains),
        mock.patch.object(auth_core, "loader_wait", browser.loader_wait),
        mock.patch.object(auth_core, "dynamic_pause", lambda *a, **k: None),
        mock.patch.object(auth_core, "type_amount", lambda *a, **k: None),
        mock.patch.object(auth_core, "dismiss_alerts", lambda *a, **k: None),
        mock.patch.object(auth_core, "method_source_options", lambda d: ["Credit Card"]),
        mock.patch.object(auth_core, "has_method_source", lambda d, m: True),
        mock.patch.object(auth_core, "wait_for_cc_method_type_options", lambda d, **k: opts),
        mock.patch.object(auth_core, "read_method_type_options", lambda d: opts),
        mock.patch.object(auth_core, "pick_method_type_token", lambda *a, **k: "100001"),
        mock.patch.object(auth_core, "Select", mock.MagicMock()),
    ]


def _fill(browser):
    patches = _fill_patches(browser)
    for p in patches:
        p.start()
    try:
        return auth_core._fill_and_submit_payment_dialog(
            mock.MagicMock(), FakeWait(), "10.00", "Finance Payment", "Credit Card",
            1, "EBCC006263", mock.MagicMock(),
        )
    finally:
        for p in reversed(patches):
            p.stop()


class NoSecondAuthorizeClick(unittest.TestCase):
    def test_normal_fill_clicks_once(self):
        b = Browser()
        self.assertEqual(_fill(b), (True, "", ""))
        self.assertEqual(b.clicks, 1)

    def test_error_after_click_reads_result_instead_of_clicking_again(self):
        """Before 11/09 the 3-try loop refilled the form and clicked Authorize again."""
        b = Browser(fail_after_click=True)
        self.assertEqual(_fill(b), (True, "", ""))
        self.assertEqual(b.clicks, 1)

    def test_intercepted_click_is_still_retried(self):
        """An intercepted click never reached PrivateCompany1, so trying again is safe."""
        b = Browser(fail_clicks={1: ElementClickInterceptedException("covered")})
        self.assertEqual(_fill(b), (True, "", ""))
        self.assertEqual(b.clicks, 2)


class AmountRecheckReClick(unittest.TestCase):
    """The "Enter an Amount Greater than $0" path in _poll_authorization_result."""

    def _poll(self, browser, grid_calls):
        driver = mock.MagicMock()
        driver.find_element.return_value.text = "Enter an Amount Greater than $0"
        calls = {"n": 0}

        def fake_fetch(d):
            calls["n"] += 1
            return grid_calls(calls["n"])

        patches = [
            mock.patch.object(auth_core, "EC", FakeEC),
            mock.patch.object(auth_core, "WebDriverWait", FakeWait),
            mock.patch.object(auth_core, "ActionChains", browser.action_chains),
            mock.patch.object(auth_core, "loader_wait", browser.loader_wait),
            mock.patch.object(auth_core, "dynamic_pause", lambda *a, **k: None),
            mock.patch.object(auth_core, "type_amount", lambda *a, **k: None),
            mock.patch.object(auth_core, "dismiss_alerts", lambda *a, **k: None),
            mock.patch.object(auth_core, "_wait_ajax_settle", lambda *a, **k: None),
            mock.patch.object(auth_core, "fetch_table_rows", fake_fetch),
        ]
        for p in patches:
            p.start()
        try:
            return auth_core._poll_authorization_result(
                driver, FakeWait(), [], 0, "10.00", 1, mock.MagicMock(), None,
            )
        finally:
            for p in reversed(patches):
                p.stop()

    def test_amount_message_re_clicks_at_most_once(self):
        b = Browser()
        out = self._poll(b, lambda n: [])   # grid never shows a new row
        self.assertEqual(b.clicks, 1)
        self.assertTrue(out.startswith("Error: PrivateCompany1 rejected the amount twice"))

    def test_no_re_click_when_a_new_row_is_already_in_the_grid(self):
        b = Browser()
        new_row = [{"Date": "11/09/2026", "Type": "Finance Payment", "Amount": "$10.00",
                    "Status": "Declined", "Payment Method": "Credit Card", "AccountNumLast4": "9387"}]
        # 1st read: nothing new yet; 2nd read (amount-message check): the row is there.
        out = self._poll(b, lambda n: [] if n == 1 else new_row)
        self.assertEqual(b.clicks, 0)
        self.assertEqual(out, "Declined")


if __name__ == "__main__":
    unittest.main()
