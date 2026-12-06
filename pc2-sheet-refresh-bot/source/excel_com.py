from __future__ import annotations

import logging
import time
from typing import Any, Callable

log = logging.getLogger("pc2_sheet_refresh")

XL_UP = -4162
XL_CALC_MANUAL = -4135
XL_CALC_AUTOMATIC = -4105
XL_PASTE_VALUES = -4163


def com_retry(action: Callable[[], Any], label: str, max_tries: int = 40) -> Any:
    last = None
    for t in range(1, max_tries + 1):
        try:
            return action()
        except Exception as exc:  # noqa: BLE001
            last = exc
            msg = str(exc)
            busy = any(
                x in msg
                for x in (
                    "Call was rejected",
                    "rejected by callee",
                    "RPC_E_CALL_REJECTED",
                    "RPC_E_SERVERCALL_RETRYLATER",
                    "0x80010001",
                    "0x8001010A",
                    "0x800AC472",
                    "-2147418111",
                    "-2147417850",
                    "-2146827282",
                    "application is busy",
                    "VBA_E_IGNORE",
                )
            )
            if not busy or t == max_tries:
                raise
            log.info("BUSY retry %s/%s on %s", t, max_tries, label)
            time.sleep(0.25 * min(t, 8))
    raise last  # pragma: no cover


def attach_excel(attach_existing: bool = True):
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    excel = None
    if attach_existing:
        try:
            excel = win32com.client.GetActiveObject("Excel.Application")
            log.info("Attached to active Excel")
        except Exception:  # noqa: BLE001
            excel = None
    if excel is None:
        excel = win32com.client.Dispatch("Excel.Application")
        excel.Visible = True
        log.info("Started new Excel")
    com_retry(lambda: setattr(excel, "DisplayAlerts", False) or True, "DisplayAlerts")
    com_retry(lambda: setattr(excel, "AskToUpdateLinks", False) or True, "AskToUpdateLinks")
    com_retry(lambda: setattr(excel, "ScreenUpdating", False) or True, "ScreenUpdating")
    try:
        com_retry(lambda: setattr(excel, "EnableEvents", False) or True, "EnableEvents")
    except Exception as exc:  # noqa: BLE001
        log.info("EnableEvents skip: %s", exc)
    try:
        com_retry(lambda: setattr(excel, "Calculation", XL_CALC_MANUAL) or True, "CalcManual")
    except Exception as exc:  # noqa: BLE001
        log.info("CalcManual skip: %s", exc)
    return excel


def find_workbook(excel, target_name: str, target_path: str | None = None):
    for i in range(1, excel.Workbooks.Count + 1):
        wb = excel.Workbooks.Item(i)
        try:
            nm = str(wb.Name)
            fp = str(wb.FullName)
        except Exception:  # noqa: BLE001
            continue
        log.info("Open: %s | %s", nm, fp)
        if nm == target_name or (target_path and target_path.lower() in fp.lower()) or target_name in nm:
            return wb
    if target_path:
        log.info("Opening %s", target_path)
        return com_retry(lambda: excel.Workbooks.Open(target_path, 0, False), "Open")
    raise FileNotFoundError(f"Workbook not open and no path: {target_name}")


def find_sheet(wb, *patterns: str):
    """patterns are case-insensitive prefix/regex-ish starts."""
    import re

    for i in range(1, wb.Worksheets.Count + 1):
        ws = wb.Worksheets.Item(i)
        name = str(ws.Name)
        for pat in patterns:
            if re.search(pat, name, re.I):
                return ws
    raise KeyError(f"Sheet not found for patterns {patterns}")


def last_row(ws, col: int = 1) -> int:
    return int(com_retry(lambda: ws.Cells(ws.Rows.Count, col).End(XL_UP).Row, "LastRow"))


def restore_excel(excel, quit_excel: bool = False) -> None:
    try:
        com_retry(lambda: setattr(excel, "Calculation", XL_CALC_AUTOMATIC) or True, "CalcAuto")
    except Exception:  # noqa: BLE001
        pass
    try:
        com_retry(lambda: setattr(excel, "EnableEvents", True) or True, "EventsOn")
    except Exception:  # noqa: BLE001
        pass
    try:
        com_retry(lambda: setattr(excel, "ScreenUpdating", True) or True, "SUOn")
    except Exception:  # noqa: BLE001
        pass
    if quit_excel:
        excel.Quit()


def run_powershell(script_path, env: dict[str, str] | None = None, timeout: int | None = None) -> int:
    """Run a PowerShell script; stream lines to the bot log. Never Quits Excel."""
    import os
    import re
    import subprocess

    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
    ]
    merged = os.environ.copy()
    if env:
        merged.update({k: str(v) for k, v in env.items()})
    log.info("Running %s", script_path)
    interesting = re.compile(
        r"(DONE|Renamed|SKIP_SAVE|SKIP_Calc|FINAL_SAVE|SAVE_START|SAVE_END|SAFETY|SETTLE|READY|CRASH|EXCEL_DEAD|WARN|Attached to|PREFLIGHT|waiting for|SAVE_RETRY|CALC_FULL|PREP_OK|AUTOSAVE|SYNC_DONE|ERROR|FAIL|FATAL|"
        r"BUSY|COM FAIL|Using |SHEET|Wrote |Cleared|Mapped|Attached|Open:|"
        r"Exception|HRESULT|0x800|RPC_E|VBA_E|rejected|busy)",
        re.I,
    )
    captured: list[str] = []
    proc = subprocess.Popen(
        cmd,
        env=merged,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            if not line:
                continue
            captured.append(line)
            if interesting.search(line):
                log.info("PS: %s", line)
            else:
                log.debug("PS: %s", line)
        rc = proc.wait(timeout=timeout)
    except Exception:
        proc.kill()
        raise
    if rc != 0:
        tail = captured[-40:] if len(captured) > 40 else captured
        log.error("PowerShell exit=%s — last %s line(s):", rc, len(tail))
        for line in tail:
            log.error("PS!: %s", line)
    return rc
