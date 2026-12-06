"""Merge per-worker Analysis Mode CSVs into one COMPLETE row set (disk recovery)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from command_center.csv_write import CSV_OUTPUT_ENCODING

COMPLETED_QUOTES_FILENAME = "completed_quote_ids.txt"


def _quote_id_from_row(row: dict[str, Any]) -> str:
    for key in ("Quote ID", "QuoteId", "quote_id"):
        val = row.get(key)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def count_completed_quotes(runs_dir: Path | str) -> int:
    path = Path(runs_dir) / COMPLETED_QUOTES_FILENAME
    if not path.is_file():
        return 0
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return 0
    return len(set(lines))


def merge_worker_results(
    runs_dir: Path | str,
    *,
    order: list[str] | None = None,
) -> list[dict[str, str]]:
    """Dedupe worker_*_results.csv by Quote ID; later files win."""
    root = Path(runs_dir)
    by_id: dict[str, dict[str, str]] = {}
    for path in sorted(root.glob("worker_*_results.csv")):
        try:
            with path.open(encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    qid = _quote_id_from_row(row)
                    if qid:
                        by_id[qid] = {k: ("" if v is None else str(v)) for k, v in row.items()}
        except OSError:
            continue
    if order:
        return [by_id[qid] for qid in order if qid in by_id]
    return list(by_id.values())


def write_complete_csv(rows: list[dict[str, str]], dest: Path) -> None:
    if not rows:
        raise ValueError("No rows to write")
    dest.parent.mkdir(parents=True, exist_ok=True)
    fieldnames: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                fieldnames.append(key)
    with dest.open("w", encoding=CSV_OUTPUT_ENCODING, newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def rehydrate_results_from_disk(
    runs_dir: Path | str,
    input_csv: Path | str | None = None,
) -> list[dict[str, str]]:
    """Build result dicts for adapter finish from worker CSVs (+ input order when given)."""
    order: list[str] | None = None
    if input_csv:
        path = Path(input_csv)
        if path.is_file():
            try:
                import payment_core as pc  # noqa: WPS433 — bot source module

                items = pc.read_payments(path)
                order = []
                for item in items:
                    qid = _quote_id_from_row(item) or str(item.get("quote_id") or "").strip()
                    if qid:
                        order.append(qid)
            except Exception:
                order = None
    return merge_worker_results(runs_dir, order=order)
