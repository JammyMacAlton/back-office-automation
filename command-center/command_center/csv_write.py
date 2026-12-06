"""CSV write helpers with Excel lock retry (Upload reference pattern).

Bot deliverable CSVs (COMPLETE, RESULTS, Rerun, sidecars) use UTF-8 **without**
BOM (`CSV_OUTPUT_ENCODING`). Input reads may still use ``utf-8-sig`` for legacy
Excel exports — see ``command_center.shared_results`` and bot ``read_*`` helpers.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, TextIO

# UTF-8 without BOM — avoids Excel labeling files "CSV UTF-8 (8)".
CSV_OUTPUT_ENCODING = "utf-8"


def open_csv_for_write(path: Path | str) -> TextIO:
    """Open a path for comma-delimited CSV output (no UTF-8 BOM)."""
    return Path(path).open("w", newline="", encoding=CSV_OUTPUT_ENCODING)


def write_with_retry(
    write_fn: Callable[[], None],
    *,
    attempts: int = 5,
    delay_seconds: float = 0.4,
) -> None:
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            write_fn()
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt >= attempts:
                break
            time.sleep(delay_seconds * attempt)
        except OSError as exc:
            # WinError 32 — file in use
            if getattr(exc, "winerror", None) == 32 or "being used by another process" in str(exc).lower():
                last_exc = exc
                if attempt >= attempts:
                    break
                time.sleep(delay_seconds * attempt)
                continue
            raise
    if last_exc is not None:
        raise last_exc


def write_results_with_retry(
    core,
    results: list,
    out_path: Path,
    *,
    bot_folder: str | None = None,
    runs_dir: Path | str | None = None,
    skip_simplified_xlsx: bool = False,
    write_simplified_csv: bool = False,
) -> None:
    write_with_retry(lambda: core.write_results(results, out_path))
    if "_COMPLETE" in Path(out_path).name.upper():
        if write_simplified_csv:
            csv_writer = getattr(core, "write_simplified_results_csv", None)
            csv_path_fn = getattr(core, "results_csv_path_for_complete", None)
            if callable(csv_writer) and callable(csv_path_fn):
                csv_path = csv_path_fn(out_path)
                try:
                    write_with_retry(lambda: csv_writer(results, csv_path))
                except Exception:
                    pass
        if not skip_simplified_xlsx:
            xlsx_writer = getattr(core, "write_simplified_results_xlsx", None)
            xlsx_path_fn = getattr(core, "results_xlsx_path_for_complete", None)
            if callable(xlsx_writer) and callable(xlsx_path_fn):
                xlsx_path = xlsx_path_fn(out_path)
                try:
                    write_with_retry(lambda: xlsx_writer(results, xlsx_path))
                except Exception:
                    pass
    if not bot_folder:
        return
    if "_COMPLETE" not in Path(out_path).name.upper():
        return
    # Mirror is bookkeeping. An import failure here (No module named 'paths'
    # when Command Center is imported as a package) must not fail the COMPLETE
    # write or skip the in-run Findings email that depends on it.
    try:
        try:
            from shared_results import mirror_run
        except ImportError:
            from command_center.shared_results import mirror_run  # type: ignore[no-redef]
        mirror_run(out_path, bot_folder, runs_dir=runs_dir)
    except Exception:
        pass


def snapshot_input_csv(csv_path: Path | str, runs_dir: Path | str) -> Path | None:
    """Copy the run's input CSV into runs_dir as input_snapshot.csv (FS-P1).

    Lets you see afterwards exactly which rows a past run was given, even if the
    operator has since edited or moved the original file. Mirrors
    FrameworkBotAdapter._snapshot_input_csv so framework and custom adapters
    produce the same artifact in the same place.

    Never raises: a failed snapshot must not stop a run that would otherwise
    succeed. Returns the destination path, or None if the copy failed.
    """
    import shutil

    try:
        src = Path(csv_path)
        if not src.is_file():
            return None
        dest_dir = Path(runs_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / "input_snapshot.csv"
        shutil.copy2(src, dest)
        return dest
    except OSError:
        return None
