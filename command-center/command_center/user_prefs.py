"""Local prefs: last CSV paths + run history (JSON, not SQLite yet)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

try:
    from paths import state_path
except ImportError:
    from command_center.paths import state_path  # type: ignore[no-redef]

HISTORY_LIMIT = 40


def _state_path() -> Path:
    return state_path()


def _default() -> dict[str, Any]:
    return {"last_csv": {}, "history": []}


def load_state() -> dict[str, Any]:
    path = _state_path()
    if not path.is_file():
        return _default()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _default()
    if not isinstance(data, dict):
        return _default()
    data.setdefault("last_csv", {})
    data.setdefault("history", [])
    return data


def save_state(data: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_last_csv(bot_id: str) -> str | None:
    path = load_state().get("last_csv", {}).get(bot_id)
    if path and Path(path).is_file():
        return path
    return None


def set_last_csv(bot_id: str, csv_path: str) -> None:
    data = load_state()
    data.setdefault("last_csv", {})[bot_id] = csv_path
    save_state(data)


def append_history(entry: dict[str, Any]) -> None:
    data = load_state()
    hist = list(data.get("history") or [])
    entry = dict(entry)
    entry.setdefault("ended_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    hist.insert(0, entry)
    data["history"] = hist[:HISTORY_LIMIT]
    save_state(data)


def list_history(limit: int = 20) -> list[dict[str, Any]]:
    return list(load_state().get("history") or [])[:limit]


def clear_history() -> int:
    """Wipe recent-run history. Returns how many entries were removed."""
    data = load_state()
    hist = list(data.get("history") or [])
    n = len(hist)
    data["history"] = []
    save_state(data)
    return n


def resolve_latest_complete_output(path: str | Path | None) -> str | None:
    """
    For COMPLETE outputs, prefer the newest sibling when Excel lock forced a
    stamped fallback (e.g. foo_COMPLETE_APPLY_20260804_101214.csv).
    """
    if not path:
        return None
    p = Path(path)
    name = p.name
    if "_COMPLETE_" not in name.upper() or p.suffix.lower() != ".csv":
        return str(p) if p.is_file() else str(p)

    # foo_COMPLETE_APPLY.csv  OR  foo_COMPLETE_APPLY_YYYYMMDD_HHMMSS.csv
    stem = name[: -len(p.suffix)]
    import re

    base_match = re.match(r"^(.*?_COMPLETE_[A-Za-z0-9]+)(?:_\d{8}_\d{6})?$", stem, re.I)
    if not base_match:
        return str(p) if p.is_file() else str(p)
    prefix = base_match.group(1)
    parent = p.parent if p.parent.as_posix() not in ("", ".") else Path.cwd()
    candidates = [
        c
        for c in parent.glob(f"{prefix}*.csv")
        if c.is_file() and c.name.upper().startswith(prefix.upper())
    ]
    if not candidates:
        return str(p) if p.is_file() else str(p)
    newest = max(candidates, key=lambda c: c.stat().st_mtime)
    return str(newest.resolve())


def patch_history_output_paths() -> None:
    """Rewrite history rows to point at the newest COMPLETE sibling when needed."""
    data = load_state()
    hist = list(data.get("history") or [])
    changed = False
    for entry in hist:
        raw = entry.get("output_path") or ""
        if not raw:
            continue
        resolved = resolve_latest_complete_output(raw)
        if resolved and resolved != raw and Path(resolved).is_file():
            entry["output_path"] = resolved
            msg = entry.get("message") or ""
            old_name = Path(raw).name
            new_name = Path(resolved).name
            if old_name and old_name in msg:
                entry["message"] = msg.replace(old_name, new_name)
            changed = True
    if changed:
        data["history"] = hist
        save_state(data)
