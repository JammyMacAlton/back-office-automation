"""Host Python for PrivateCompany2 scrape subprocess bots (FS-B38).

Command Center.exe is frozen and cannot run scrape_run.py / run_apply.py itself.
Those bots spawn a real python.exe. Owner's PC has beautifulsoup4 and the rest
installed; other fleet PCs often have Python with none of those packages, so the
run dies on `from bs4 import BeautifulSoup` before any scrape starts.

This helper picks the first interpreter that can import the scrape stack. If none
can, it pip-installs the packages into the first real python.exe and checks again.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRAPE_IMPORTS = "bs4, lxml, requests, pandas, selenium, openpyxl, rich"
SCRAPE_PIP = (
    "beautifulsoup4",
    "lxml",
    "requests",
    "pandas",
    "selenium",
    "openpyxl",
    "rich",
)
_PROBE = f"import {SCRAPE_IMPORTS}"
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_VERSIONS = ("Python312", "Python314", "Python313", "Python311")


def _run_kw() -> dict:
    kw: dict = {"capture_output": True, "text": True, "timeout": 45}
    if _CREATE_NO_WINDOW:
        kw["creationflags"] = _CREATE_NO_WINDOW
    return kw


def python_candidates(
    *,
    localappdata: str | Path | None = None,
    which_python: str | None | object = ...,
    extra: list[str] | None = None,
) -> list[str]:
    """Installed python.exe paths, 3.12 first (same order as command_center.fleet_jobs)."""
    local = Path(localappdata if localappdata is not None else os.environ.get("LOCALAPPDATA", "") or "")
    out: list[str] = []
    for ver in _VERSIONS:
        exe = local / "Programs" / "Python" / ver / "python.exe"
        if exe.is_file():
            out.append(str(exe))
    found = shutil.which("python") if which_python is ... else which_python
    if found and "windowsapps" not in str(found).casefold() and str(found) not in out:
        out.append(str(found))
    if extra:
        for item in extra:
            if item and item not in out:
                out.append(item)
    if not getattr(sys, "frozen", False) and sys.executable not in out:
        name = Path(sys.executable).name.lower()
        if name not in ("command center.exe", "pythonw.exe"):
            out.append(sys.executable)
    return out


def find_python_exe(**kwargs) -> str:
    cands = python_candidates(**kwargs)
    if not cands:
        raise RuntimeError(
            "Python 3.12+ not found. Install Python from python.org (not the Microsoft Store), "
            "then this bot can install its scrape packages on first Start."
        )
    return cands[0]


def has_scrape_deps(python_exe: str) -> bool:
    try:
        proc = subprocess.run([python_exe, "-c", _PROBE], **_run_kw())
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def pip_install_scrape_deps(python_exe: str) -> tuple[bool, str]:
    cmd = [python_exe, "-m", "pip", "install", "--disable-pip-version-check", *SCRAPE_PIP]
    kw = _run_kw()
    kw["timeout"] = 300
    try:
        proc = subprocess.run(cmd, **kw)
    except subprocess.TimeoutExpired:
        return False, "pip install timed out after 300s"
    except OSError as exc:
        return False, str(exc)
    text = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
    return proc.returncode == 0, text[-800:]


def _pip_hint(python_exe: str) -> str:
    pkgs = " ".join(SCRAPE_PIP)
    return f'"{python_exe}" -m pip install {pkgs}'


def ensure_scrape_python(*, install: bool = True, candidates: list[str] | None = None) -> str:
    """Return a python.exe that can import the scrape stack.

    install=True (Start): pip-install into the first interpreter if every candidate is missing packages.
    install=False (validate): return an interpreter that already has packages, or raise a pip hint.
    """
    cands = list(candidates) if candidates is not None else python_candidates()
    if not cands:
        raise RuntimeError(
            "Python 3.12+ not found. Install Python from python.org (not the Microsoft Store), "
            "then this bot can install its scrape packages on first Start."
        )
    for py in cands:
        if has_scrape_deps(py):
            return py
    py = cands[0]
    if not install:
        raise RuntimeError(
            f"Python at {py} is missing scrape packages ({SCRAPE_IMPORTS}). "
            f"Start the bot once so it can install them, or run: {_pip_hint(py)}"
        )
    ok, detail = pip_install_scrape_deps(py)
    if ok and has_scrape_deps(py):
        return py
    extra = f" Auto-install failed: {detail}" if detail else ""
    raise RuntimeError(
        f"Python at {py} is missing scrape packages ({SCRAPE_IMPORTS}).{extra} "
        f"On that computer run: {_pip_hint(py)}"
    )
