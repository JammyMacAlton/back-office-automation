"""Mid-run row progress for fleet monitoring (Work Log/Live).

Each active run writes JSONL rows under Results/Work Log/Live/<hostname>/<run_id>/.
Remote hubs read these after OneDrive sync — same transport as Fleet heartbeats.
Never raises from bot hot paths.
"""

from __future__ import annotations

import json
import logging
import os
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

_LOG = logging.getLogger(__name__)

LIVE_SEGMENT = Path("Results") / "Work Log" / "Live"

_ADMIN_HUB = Path(
    r"C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _safe_segment(text: str) -> str:
    cleaned = "".join(c if c not in '<>:"/\\|?*' else "_" for c in (text or "").strip())
    return cleaned.strip(" .") or "Unknown"


class LiveRunTracker:
    """Append-only progress for one bot run."""

    def __init__(
        self,
        *,
        bot_folder: str,
        bot_id: str,
        total_rows: int,
        csv_name: str,
        workers: int,
    ) -> None:
        self.bot_folder = _safe_segment(bot_folder)
        self.bot_id = str(bot_id or "")
        self.total_rows = max(0, int(total_rows or 0))
        self.csv_name = str(csv_name or "")
        self.workers = max(1, int(workers or 1))
        self.hostname = socket.gethostname()
        self.user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        self.run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.started_at = _now_iso()
        self._run_dir_name = f"{self.run_id}_{self.bot_folder}"
        self._finished = False

    def _run_dirs(self) -> list[Path]:
        rel = LIVE_SEGMENT / self.hostname / self._run_dir_name
        dirs: list[Path] = []
        seen: set[str] = set()
        shared_base = (
            Path.home()
            / "OneDrive - PrivateCompany"
            / "Desktop"
            / "Data Shared Drive"
            / "New UI for Bot Test"
            / "dist"
            / "Command Center"
        )
        for base in (hub_root(), _ADMIN_HUB, shared_base):
            if not base.is_dir():
                continue
            path = (base / rel).resolve()
            key = str(path).casefold()
            if key in seen:
                continue
            seen.add(key)
            dirs.append(path)
        return dirs

    def _write_json(self, name: str, payload: dict[str, Any]) -> None:
        text = json.dumps(payload, indent=2) + "\n"
        for folder in self._run_dirs():
            try:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / name).write_text(text, encoding="utf-8")
            except OSError:
                _LOG.debug("live progress write failed: %s", folder / name, exc_info=True)

    def _append_jsonl(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        for folder in self._run_dirs():
            try:
                folder.mkdir(parents=True, exist_ok=True)
                with (folder / "progress.jsonl").open("a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError:
                _LOG.debug("live progress append failed: %s", folder, exc_info=True)

    def start(self) -> None:
        self._write_json(
            "manifest.json",
            {
                "run_id": self.run_id,
                "bot_folder": self.bot_folder,
                "bot_id": self.bot_id,
                "hostname": self.hostname,
                "user": self.user,
                "started_at": self.started_at,
                "csv_name": self.csv_name,
                "total_rows": self.total_rows,
                "workers": self.workers,
                "state": "running",
            },
        )

    def append_row(self, rec: dict[str, Any], counters: dict[str, Any] | None = None) -> None:
        if self._finished:
            return
        row = {
            "ts": _now_iso(),
            "quote_id": rec.get("quote_id") or rec.get("Quote ID") or "",
            "name": rec.get("name") or rec.get("Name") or "",
            "status": rec.get("status") or rec.get("Status") or "",
            "error_type": rec.get("error_type") or "",
            "loan_id": rec.get("loan_id") or rec.get("Loan Id") or "",
            "error_message": (rec.get("error_message") or rec.get("Message") or "")[:240],
            "counters": dict(counters or {}),
        }
        self._append_jsonl(row)
        summary = {
            "run_id": self.run_id,
            "bot_folder": self.bot_folder,
            "hostname": self.hostname,
            "updated_at": row["ts"],
            "state": "running",
            "total_rows": self.total_rows,
            "counters": dict(counters or {}),
            "last_row": {
                "quote_id": row["quote_id"],
                "name": row["name"],
                "status": row["status"],
            },
        }
        self._write_json("summary.json", summary)

    def finish(
        self,
        *,
        counters: dict[str, Any] | None = None,
        stopped: bool = False,
        incomplete: bool = False,
    ) -> None:
        if self._finished:
            return
        self._finished = True
        state = "stopped" if stopped else ("incomplete" if incomplete else "finished")
        self._write_json(
            "summary.json",
            {
                "run_id": self.run_id,
                "bot_folder": self.bot_folder,
                "hostname": self.hostname,
                "started_at": self.started_at,
                "finished_at": _now_iso(),
                "state": state,
                "total_rows": self.total_rows,
                "counters": dict(counters or {}),
            },
        )
        manifest = {
            "run_id": self.run_id,
            "bot_folder": self.bot_folder,
            "bot_id": self.bot_id,
            "hostname": self.hostname,
            "user": self.user,
            "started_at": self.started_at,
            "finished_at": _now_iso(),
            "csv_name": self.csv_name,
            "total_rows": self.total_rows,
            "workers": self.workers,
            "state": state,
        }
        self._write_json("manifest.json", manifest)


def discover_live_roots(extra_bases: list[Path] | None = None) -> list[Path]:
    """Roots that may contain Work Log/Live (hub, admin copy, shared dist)."""
    bases: list[Path] = [hub_root(), _ADMIN_HUB]
    shared = (
        Path.home()
        / "OneDrive - PrivateCompany"
        / "Desktop"
        / "Data Shared Drive"
        / "New UI for Bot Test"
        / "dist"
        / "Command Center"
    )
    bases.append(shared)
    if extra_bases:
        bases.extend(extra_bases)
    roots: list[Path] = []
    seen: set[str] = set()
    for base in bases:
        if not base.is_dir():
            continue
        live = base / LIVE_SEGMENT
        key = str(live.resolve()).casefold()
        if key in seen:
            continue
        seen.add(key)
        roots.append(live)
    return roots


def find_live_run(hostname: str, run_id: str | None = None) -> Path | None:
    """Newest live run folder for a hostname (optionally matching run_id prefix)."""
    host = _safe_segment(hostname)
    best: Path | None = None
    best_mtime = -1.0
    for live_root in discover_live_roots():
        host_dir = live_root / host
        if not host_dir.is_dir():
            continue
        for folder in host_dir.iterdir():
            if not folder.is_dir():
                continue
            if run_id and not folder.name.startswith(str(run_id)):
                continue
            try:
                mtime = folder.stat().st_mtime
            except OSError:
                continue
            if mtime > best_mtime:
                best_mtime = mtime
                best = folder
    return best


def read_live_summary(hostname: str, run_id: str | None = None) -> dict[str, Any] | None:
    folder = find_live_run(hostname, run_id)
    if folder is None:
        return None
    path = folder / "summary.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data["folder"] = str(folder)
            return data
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return None


def tail_progress_rows(folder: Path, limit: int = 5) -> list[dict[str, Any]]:
    path = folder / "progress.jsonl"
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines[-max(1, limit) :]:
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
        except json.JSONDecodeError:
            continue
    return rows
