"""Bounded browser shutdown.

`driver.quit()` can block forever when Chrome is wedged — a modal left open, a
renderer that stopped answering, a page mid-navigation. Wrapping it in
`try/except` does not help: that catches exceptions, it cannot interrupt a
blocking call. When it hangs, three things follow:

    1. the Chrome window survives (orphaned),
    2. the worker process stays alive, stuck on that line,
    3. the run never reaches _finish(), so no run_summary.json, no cleanup,
       and no Twilio SMS.

The operator then force-stops, which marks the run `stopped` — and the SMS
guard (`if send_sms and not stopped and results`) deliberately suppresses the
text. So a hung quit silently costs you the completion notification too.

`safe_quit()` bounds the call: quit runs on a daemon thread, and if it does not
return in time the chromedriver process is killed directly. Never raises, never
blocks longer than `timeout`.

This runs *after* all row processing, so it cannot affect anything that touches
a payment.
"""
from __future__ import annotations

import logging
import subprocess
import threading

_LOG = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 8.0


def _driver_pid(driver) -> int | None:
    """chromedriver's own PID, if Selenium still exposes it."""
    try:
        proc = getattr(getattr(driver, "service", None), "process", None)
        return int(proc.pid) if proc is not None and proc.pid else None
    except Exception:  # noqa: BLE001 - never let diagnostics break shutdown
        return None


def _kill_pid(pid: int) -> bool:
    """taskkill /T so Chrome children die with the driver."""
    try:
        completed = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=10,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return completed.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def safe_quit(driver, timeout: float = DEFAULT_TIMEOUT, log=None) -> str:
    """Close a Selenium driver without ever hanging the caller.

    Returns one of: "clean", "killed", "failed", "none" — useful for logging
    and for spotting bots that routinely need the kill path.
    """
    if driver is None:
        return "none"

    say = log if callable(log) else _LOG.info

    # Grab the PID *before* quitting; after a successful quit it is gone.
    pid = _driver_pid(driver)
    done = threading.Event()

    def _worker() -> None:
        try:
            driver.quit()
        except Exception as exc:  # noqa: BLE001 - a failed quit is still a quit attempt
            _LOG.debug("driver.quit() raised: %s", exc)
        finally:
            done.set()

    t = threading.Thread(target=_worker, name="safe-quit", daemon=True)
    t.start()

    if done.wait(timeout):
        return "clean"

    # Still blocked. The thread is a daemon so it cannot hold the process open;
    # kill the driver out from under it and move on.
    say(f"Browser did not close within {timeout:.0f}s — killing chromedriver.")
    if pid and _kill_pid(pid):
        return "killed"

    say("Could not kill chromedriver by PID; hub cleanup will sweep it.")
    return "failed"


def bind_safe_quit(driver, timeout: float = DEFAULT_TIMEOUT, log=None):
    """Make `driver.quit()` bounded, at the point the driver is created.

    Rebinds the instance's `quit` so every existing call site is covered without
    editing it — `driver.quit()`, `self.driver.quit()` and
    `holder["driver"].quit()` all resolve to the same instance. Selenium's
    WebDriver has no __slots__ anywhere in its MRO, so instance assignment is
    safe.

    Idempotent: binding twice is a no-op. Returns the driver so it can wrap a
    creation expression directly:

        return bind_safe_quit(webdriver.Chrome(options=options))
    """
    if driver is None or getattr(driver, "_safe_quit_bound", False):
        return driver

    original_quit = driver.quit

    def _bounded_quit():
        return safe_quit(_Original(original_quit, driver), timeout=timeout, log=log)

    try:
        driver.quit = _bounded_quit
        driver._safe_quit_bound = True
    except Exception:  # noqa: BLE001 - never block driver creation over this
        _LOG.debug("could not bind safe quit; leaving driver.quit as-is")
    return driver


class _Original:
    """Adapter so safe_quit() can drive the pre-rebind quit and still find the PID."""

    def __init__(self, original_quit, driver):
        self._q = original_quit
        self.service = getattr(driver, "service", None)

    def quit(self):
        self._q()
