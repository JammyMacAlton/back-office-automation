"""Read <select> option labels when PrivateCompany1 hides ddlSourceType (tile UI, 2026-12-04).

Selenium WebElement.text is empty for hidden options; textContent still holds ACH Checking / Visa labels.
"""
from __future__ import annotations


def option_text(opt) -> str:
    if opt is None:
        return ""
    txt = (getattr(opt, "text", None) or "").strip()
    if txt:
        return txt
    if hasattr(opt, "get_attribute"):
        txt = (opt.get_attribute("textContent") or "").strip()
    return txt


def selected_option_text_js(driver, select_element) -> str:
    """Read the selected <option> label via JS (works when the select is hidden)."""
    try:
        return (
            driver.execute_script(
                """
                const el = arguments[0];
                if (!el || el.selectedIndex < 0) return '';
                const o = el.options[el.selectedIndex];
                return (o.text || o.textContent || o.innerText || '').replace(/\\s+/g, ' ').trim();
                """,
                select_element,
            )
            or ""
        ).strip()
    except Exception:
        return ""


def option_text_js_fragment() -> str:
    """JS expression: label for selected option on element `el` (a <select>)."""
    return (
        "(function(el){"
        "if(!el||!el.options||el.selectedIndex<0)return '';"
        "const o=el.options[el.selectedIndex];"
        "return (o.text||o.textContent||'').replace(/\\s+/g,' ').trim();"
        "})(el)"
    )