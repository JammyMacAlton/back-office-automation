"""Copy COMPLETE run outputs into Results\\ for admin review in Cursor."""

from __future__ import annotations

import csv
import json
import logging
import os
import shutil
import socket
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

try:
    from run_errors import read_run_outcomes, summarize_outcome_messages
except ImportError:  # package-style import from adapters
    from command_center.run_errors import (  # type: ignore[no-redef]
        read_run_outcomes,
        summarize_outcome_messages,
    )

try:
    from sync_run_feedback import append_from_mirror
except ImportError:
    from command_center.sync_run_feedback import append_from_mirror  # type: ignore[no-redef]

_LOG = logging.getLogger(__name__)

_HUB_PROJECT = Path(
    r"C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test"
)

_ERROR_SAMPLE_STATUSES = {"error", "failed", "failure", "fail", "skipped"}
_FAIL_STATUSES = {"error", "failed", "failure", "fail"}
_SUCCESS_STATUSES = {"success"}


def _lower_counts(counts: dict[str, int]) -> dict[str, int]:
    """Case-fold Status counts so SUCCESS/Success/success and FAIL/fail tally together."""
    out: dict[str, int] = {}
    for status, n in counts.items():
        key = status.strip().lower()
        out[key] = out.get(key, 0) + n
    return out


def _safe_name(name: str) -> str:
    cleaned = "".join(c if c not in '<>:"/\\|?*' else "_" for c in (name or "").strip())
    return cleaned.strip(" .") or "Unknown"


def _results_root() -> Path:
    return hub_root() / "Results"


def _admin_hub_results() -> Path | None:
    if _HUB_PROJECT.is_dir():
        return _HUB_PROJECT / "Results"
    return None


def _already_in_results(path: Path) -> bool:
    parts = {p.casefold() for p in path.parts}
    return "results" in parts


def _bot_version(bot_folder: str) -> str:
    manifest = hub_root() / "bots" / bot_folder / "bot_manifest.json"
    if not manifest.is_file():
        return ""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(data.get("version") or "")


def _status_counts(csv_path: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    try:
        with csv_path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
            for row in csv.DictReader(handle):
                status = (row.get("Status") or row.get("status") or "").strip() or "(blank)"
                counts[status] = counts.get(status, 0) + 1
    except OSError:
        pass
    return counts


def _copy_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)


def _safe_scan_file(path: Path) -> bool:
    """Scan-mode Results copies stay free of COMPLETE payment extracts."""
    if not path.is_file():
        return False
    return "COMPLETE" not in path.name.upper()


def _finish_mirror(dest_dir: Path, bot: str, bot_folder: str, summary: dict[str, Any]) -> None:
    (dest_dir / "run_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    hub_root_results = _admin_hub_results()
    if hub_root_results is not None:
        hub_dir = hub_root_results / bot / dest_dir.name
        if dest_dir.resolve() != hub_dir.resolve():
            shutil.copytree(dest_dir, hub_dir, dirs_exist_ok=True)
    try:
        append_from_mirror(dest_dir, bot_folder)
    except Exception:
        _LOG.warning("run feedback sync failed for %s", bot_folder, exc_info=True)


def mirror_run(
    complete_csv: Path | str,
    bot_folder: str,
    runs_dir: Path | str | None = None,
    extra: list[Path | str] | None = None,
) -> Path | None:
    """Copy a finished run into Results\\<bot>\\<timestamp>\\. Never raises."""
    try:
        src = Path(complete_csv)
        if not src.is_file():
            return None
        if "_COMPLETE" not in src.name.upper():
            return None
        if _already_in_results(src):
            return None
        bot = _safe_name(bot_folder)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_dir = _results_root() / bot / stamp
        dest_dir.mkdir(parents=True, exist_ok=True)
        _copy_file(src, dest_dir / src.name)

        runs_path = Path(runs_dir) if runs_dir else None
        if runs_path and runs_path.is_dir():
            snap = runs_path / "input_snapshot.csv"
            if snap.is_file():
                _copy_file(snap, dest_dir / "input_snapshot.csv")
            for log in sorted(runs_path.glob("worker_*.log")):
                _copy_file(log, dest_dir / log.name)

        for item in extra or []:
            extra_path = Path(item)
            if extra_path.is_file():
                _copy_file(extra_path, dest_dir / extra_path.name)

        outcome_info = read_run_outcomes(src, bot_folder=bot_folder)
        grouped = summarize_outcome_messages(src, bot_folder=bot_folder)
        counts = _status_counts(src)
        sample = []
        if outcome_info.get("ok"):
            rows = outcome_info.get("errors") or []
            priority = [
                row
                for row in rows
                if (row.get("status") or "").lower() in _ERROR_SAMPLE_STATUSES
            ]
            sample_rows = priority[:20] if priority else rows[:20]
            sample = [
                {
                    "record_id": row.get("record_id") or row.get("quote_id") or "",
                    "status": row.get("status") or "",
                    "message": (row.get("message") or "")[:240],
                    "cause": (row.get("cause") or "")[:240],
                }
                for row in sample_rows
            ]
        lc = _lower_counts(counts)
        fail_count = sum(n for s, n in lc.items() if s in _FAIL_STATUSES)
        skip_count = lc.get("skipped", 0)
        total_rows = int(outcome_info.get("total_rows") or sum(counts.values()) or 0)
        if any(s in _SUCCESS_STATUSES for s in lc):
            # Explicit SUCCESS status: count only those rows (FAIL / INCOMPLETE are not success).
            success_count = sum(n for s, n in lc.items() if s in _SUCCESS_STATUSES)
        else:  # bots with no explicit success status keep the old behaviour
            success_count = max(0, total_rows - int(outcome_info.get("count") or 0))
        summary: dict[str, Any] = {
            "bot": bot,
            "bot_version": _bot_version(bot_folder),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "machine": socket.gethostname(),
            "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
            "operator_complete_csv": str(src),
            "shared_complete_csv": str(dest_dir / src.name),
            "runs_dir": str(runs_path) if runs_path else "",
            "status_counts": counts,
            "success_count": success_count,
            "fail_count": fail_count,
            "skip_count": skip_count,
            "error_count": int(outcome_info.get("count") or 0),
            "total_rows": total_rows,
            "top_skip_reasons": grouped.get("top_skip_reasons") or [],
            "top_error_reasons": grouped.get("top_error_reasons") or [],
            "sample_errors": sample,
        }
        _finish_mirror(dest_dir, bot, bot_folder, summary)
        return dest_dir
    except Exception:
        _LOG.warning("mirror_run failed for %s", complete_csv, exc_info=True)
        return None


def mirror_scan_run(
    anchor: Path | str,
    bot_folder: str,
    runs_dir: Path | str | None = None,
    extra: list[Path | str] | None = None,
) -> Path | None:
    """Copy a toggle-ON scan finish into Results when no COMPLETE file exists.

    Anchor is usually combined_tracking.csv. COMPLETE extracts are never copied.
    """
    try:
        src = Path(anchor)
        if not _safe_scan_file(src):
            return None
        if _already_in_results(src):
            return None
        bot = _safe_name(bot_folder)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_dir = _results_root() / bot / stamp
        dest_dir.mkdir(parents=True, exist_ok=True)
        _copy_file(src, dest_dir / src.name)

        runs_path = Path(runs_dir) if runs_dir else None
        if runs_path and runs_path.is_dir():
            snap = runs_path / "input_snapshot.csv"
            if snap.is_file():
                _copy_file(snap, dest_dir / "input_snapshot.csv")
            notify = runs_path / "email_notify.json"
            if notify.is_file():
                _copy_file(notify, dest_dir / notify.name)
            for log in sorted(runs_path.glob("worker_*.log")):
                _copy_file(log, dest_dir / log.name)

        for item in extra or []:
            extra_path = Path(item)
            if _safe_scan_file(extra_path) and extra_path.resolve() != src.resolve():
                _copy_file(extra_path, dest_dir / extra_path.name)

        counts = _status_counts(src)
        total_rows = sum(counts.values())
        lc = _lower_counts(counts)
        fail_count = sum(n for s, n in lc.items() if s in _FAIL_STATUSES)
        skip_count = lc.get("skipped", 0)
        success_count = lc.get("success", 0)
        if success_count == 0 and total_rows:
            success_count = max(0, total_rows - fail_count - skip_count)
        summary: dict[str, Any] = {
            "bot": bot,
            "bot_version": _bot_version(bot_folder),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "machine": socket.gethostname(),
            "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
            "scan_mode": True,
            "operator_complete_csv": "",
            "shared_complete_csv": "",
            "anchor_csv": str(src),
            "shared_anchor_csv": str(dest_dir / src.name),
            "runs_dir": str(runs_path) if runs_path else "",
            "status_counts": counts,
            "success_count": success_count,
            "fail_count": fail_count,
            "skip_count": skip_count,
            "error_count": fail_count,
            "total_rows": total_rows,
            "top_skip_reasons": [],
            "top_error_reasons": [],
            "sample_errors": [],
        }
        _finish_mirror(dest_dir, bot, bot_folder, summary)
        return dest_dir
    except Exception:
        _LOG.warning("mirror_scan_run failed for %s", anchor, exc_info=True)
        return None
