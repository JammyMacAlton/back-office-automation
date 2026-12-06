"""
Hub path resolution for source runs and frozen (PyInstaller) portable builds.

Frozen layout:
  <hub>/Command Center.exe
  <hub>/_internal/          # sys._MEIPASS
  <hub>/bots.json
  <hub>/bots/
  <hub>/command_center/user_state.json   # writable prefs
"""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False)) or hasattr(sys, "_MEIPASS")


def hub_root() -> Path:
    """Directory that contains bots.json and bots/ (next to the exe when frozen)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_root() -> Path:
    """Bundled read-only assets (UI HTML). sys._MEIPASS when frozen."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def state_path() -> Path:
    """Writable user_state.json — always beside the hub root, never inside _MEIPASS."""
    return hub_root() / "command_center" / "user_state.json"


def ui_index_path() -> Path:
    return resource_root() / "ui" / "index.html"


def build_stamp_path() -> Path:
    """Identity of the running build.

    Lives inside the frozen bundle rather than beside it. The bundle is locked
    while the app runs, so OneDrive cannot swap it out from under a coworker —
    which is exactly what makes it a trustworthy report of what is executing.
    """
    return resource_root() / "build_stamp.json"


def shutdown_flag_path() -> Path:
    """Admin drop-file: when present, Command Center exits (shared-folder stop)."""
    return hub_root() / "shutdown.flag"
