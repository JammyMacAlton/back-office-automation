"""Preview CSV input row counts before a bot run (header excluded)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def ok_preview(
    row_count: int,
    *,
    unique_count: int | None = None,
    approximate: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": True, "row_count": int(row_count)}
    if unique_count is not None and unique_count != row_count:
        out["unique_count"] = int(unique_count)
        skipped = row_count - unique_count
        out["note"] = (
            f"{skipped} duplicate row(s) will be skipped"
            if skipped != 1
            else "1 duplicate row will be skipped"
        )
    if approximate:
        out["approximate"] = True
    return out


def err_preview(error: str) -> dict[str, Any]:
    return {"ok": False, "error": str(error)}


def approximate_csv_rows(csv_path: str) -> dict[str, Any]:
    """Fallback when adapter has no preview_input — non-empty data lines minus header."""
    path = Path(csv_path)
    if not path.is_file():
        return err_preview(f"CSV not found: {csv_path}")
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return err_preview(str(exc))
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        return err_preview("CSV has no data rows")
    data_rows = max(0, len(lines) - 1)
    if data_rows == 0:
        return err_preview("CSV has no data rows")
    return ok_preview(data_rows, approximate=True)


def preview_input_rows(adapter: Any, csv_path: str) -> dict[str, Any]:
    preview_fn = getattr(adapter, "preview_input", None)
    if callable(preview_fn):
        try:
            result = preview_fn(csv_path)
            if isinstance(result, dict):
                return result
        except Exception as exc:  # noqa: BLE001
            return err_preview(str(exc))
    lower = str(csv_path).lower()
    if lower.endswith((".csv", ".txt")):
        return approximate_csv_rows(csv_path)
    return err_preview("Row preview is not available for this file type.")
