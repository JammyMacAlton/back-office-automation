"""
QoL-04 settle-aware pauses (Auth Cron reference, shared for payment_core bots).
"""

from __future__ import annotations

import os
import time

from selenium import webdriver
from selenium.common.exceptions import WebDriverException


def interruptible_sleep(seconds: float, stop_event=None) -> None:
    if seconds <= 0:
        return
    if stop_event is None:
        time.sleep(seconds)
        return
    if stop_event.wait(seconds):
        raise RuntimeError("Stop requested")


def ajax_idle(driver: webdriver.Chrome) -> bool:
    try:
        return bool(
            driver.execute_script(
                "return (typeof Sys === 'undefined' || !Sys.WebForms || "
                "!Sys.WebForms.PageRequestManager.getInstance().get_isInAsyncPostBack());"
            )
        )
    except Exception:
        return True


def page_is_settled(driver: webdriver.Chrome) -> bool:
    try:
        ready = driver.execute_script("return document.readyState === 'complete';")
        if not ready:
            return False
        busy = driver.execute_script(
            "return typeof jQuery !== 'undefined' && jQuery.active > 0;"
        )
        if busy:
            return False
        return ajax_idle(driver)
    except Exception:
        return True


def pause_ceiling(kind: str) -> float:
    max_s = float(os.getenv("BOT_PAUSE_SECONDS", "0") or "0")
    if max_s > 0:
        return max_s
    if kind == "postback":
        return float(os.getenv("BOT_POSTBACK_SETTLE_SECONDS", "8") or "8")
    if kind == "page":
        return 15.0
    return 0.0


def ui_pause(seconds: float = 0, *, stop_event=None) -> None:
    """Short yield for UI steps; respects BOT_PAUSE_SECONDS as ceiling when seconds > 0."""
    floor = float(os.getenv("BOT_PAUSE_FLOOR", "0.12") or "0.12")
    env_max = float(os.getenv("BOT_PAUSE_SECONDS", "0") or "0")
    delay = floor
    if seconds > 0:
        delay = min(seconds, env_max) if env_max > 0 else seconds
    elif env_max > 0:
        delay = min(floor, env_max)
    interruptible_sleep(delay, stop_event)


def dynamic_pause(
    driver: webdriver.Chrome,
    *,
    kind: str = "postback",
    stop_event=None,
) -> None:
    """Poll until page settled; ceiling from BOT_PAUSE_SECONDS / kind defaults."""
    floor = float(os.getenv("BOT_PAUSE_FLOOR", "0.12") or "0.12")
    interruptible_sleep(floor, stop_event)
    if kind == "ui":
        return
    ceiling = pause_ceiling(kind)
    deadline = time.monotonic() + max(ceiling, 0.5)
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Stop requested")
        if page_is_settled(driver):
            interruptible_sleep(0.08, stop_event)
            if page_is_settled(driver):
                return
        interruptible_sleep(0.1, stop_event)


def step_delay(
    seconds: float,
    driver: webdriver.Chrome | None = None,
    *,
    kind: str = "ui",
    stop_event=None,
) -> None:
    """Drop-in replacement for payment_core step_delay — QoL-04 aware when driver given."""
    if driver is not None and kind != "ui":
        dynamic_pause(driver, kind=kind, stop_event=stop_event)
        return
    ui_pause(seconds, stop_event=stop_event)
