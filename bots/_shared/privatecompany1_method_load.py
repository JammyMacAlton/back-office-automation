"""Click a saved payment method in PrivateCompany1's Add/Edit Payment Method dialog until it has really loaded (2026-12-04).

PrivateCompany1's new screen (12/04) opens on an empty "New payment method" form with the saved methods as chips at the top.
A click on a chip sometimes does not load it, and the form can be half-filled for a moment (owner name first, ACH
details later) - reading too early turned real cards into "No card on file" and ACH into "blank card".

Loaded = the screen says "Editing <that method>" (new screen). Where there is no such heading (old screen), the
fallback is "the form fields changed". Not loaded after a wait -> click the same chip again (3 clicks in all).
Only selects the method; never saves anything. Proven read-only on 12/04 with other bots and the Contract
Card Vault (ACH <QUOTE_IDS>, card <QUOTE_ID>).
"""
from __future__ import annotations

import time
from typing import Callable

EDITING_STATE_JS = (
    "const t = document.body.innerText || '';"
    "if (arguments[0] && t.indexOf('Editing ' + arguments[0]) >= 0) return 'match';"
    "return (t.indexOf('New payment method') >= 0 || /Editing [^ ]/.test(t)) ? 'other' : 'none';"
)
FIELD_IDS = ("txtOwnerName", "txtCreditCardNum", "txtACHAccountNum", "txtACHTransitNum")


def item_label(element) -> str:
    """The chip's text, e.g. 'Visa ....9283' (whitespace collapsed)."""
    try:
        return " ".join((element.get_attribute("textContent") or "").split())
    except Exception:
        return ""


def editing_state(driver, item_text: str) -> str:
    """'match' = "Editing <item_text>" is shown; 'other' = another method or the empty new form; 'none' = no heading."""
    try:
        return str(driver.execute_script(EDITING_STATE_JS, item_text or ""))
    except Exception:
        return "none"


def form_fields(driver) -> tuple:
    """Current values of the owner / card / ACH fields (for the old-screen fallback)."""
    out = []
    for fid in FIELD_IDS:
        try:
            els = driver.find_elements("id", fid)
            out.append((els[0].get_attribute("value") or "").strip() if els else "")
        except Exception:
            out.append("")
    return tuple(out)


def click_until_loaded(
    driver,
    target,
    item_text: str,
    *,
    before: tuple | None = None,
    refind: Callable[[], object] | None = None,
    tries: int = 3,
    wait_s: float = 3.0,
    poll: float = 0.15,
    log: Callable[[str], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> bool:
    """Click `target` (a chip) and wait until that method is loaded; re-click up to `tries` clicks in all.
    `before` = form_fields() taken before the first click (old-screen fallback). Returns True when loaded."""
    log = log or (lambda _m: None)
    if before is None:
        before = form_fields(driver)
    for n in range(1, max(1, tries) + 1):
        if n > 1:
            log(f"Re-click {n}/{tries}: payment method '{item_text}' did not load yet.")
        try:
            driver.execute_script("arguments[0].click();", target)
        except Exception:
            target = refind() if refind else None
            if target is None:
                log(f"Re-click {n}/{tries} not possible: payment method '{item_text}' is no longer listed.")
                return False
            driver.execute_script("arguments[0].click();", target)
        end = clock() + wait_s
        while True:
            state = editing_state(driver, item_text)
            if state == "match":
                return True
            if state == "none" and form_fields(driver) != before:
                return True
            if clock() >= end:
                break
            sleep(poll)
    log(f"Payment method '{item_text}' did not load after {tries} clicks.")
    return False


def find_item_by_label(driver, item_text: str, css: str = "ul.rlbList li.rlbItem"):
    """Re-find a chip by its text after PrivateCompany1 redrew the list (stale element)."""
    try:
        for li in driver.find_elements("css selector", css):
            if item_label(li) == item_text:
                return li
    except Exception:
        pass
    return None
