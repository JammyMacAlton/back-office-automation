"""Dialer phone de-duplication (Owner 2026-10-20): the same telephone number must never appear twice in a
dialer file that goes to PrivateCompany7.

Normalizing a number (normalize_phone):
  digits only (a trailing Excel ".0" is dropped first); an 11-digit number that starts with 1 loses the 1.
  Anything that is not then exactly 10 digits (blank, short, too long, an extension) is IGNORED for matching:
  it is never called a duplicate (the sheet's own bad-phone check decides whether that row goes out).

Keep rule (dedupe_rows) - FIRST ROW WINS, in the order the rows already have (the sheet's / list's own order,
which is its priority order):
  * A later row whose PRIMARY phone (the first phone column) is a number already used is REMOVED.
  * A later row whose primary phone is new, but where another phone column repeats a number already used
    (in an earlier row or earlier in the same row), is KEPT and only that one cell is blanked.
  * A row with no usable primary phone whose usable numbers are ALL already used is REMOVED.
  * Rows with no usable number at all are left alone.
Every removed row / blanked cell is reported (DedupeResult.removed) so the caller can log it and write a
sidecar CSV (write_removed_csv). assert_no_duplicate_phones() is the final gate before an upload/export.

2026-11-10 Owner: "do not dedupe I want raw numbers sent, Ops Agent will dedupe on her end" (LIST_ID_A Delinquent
). PHONE_DEDUPE_ENABLED = False turns the dedupe OFF everywhere this module is used (PC2 Cron Chain exports
and upload gate): dedupe_rows()
returns every row unchanged (nothing removed or blanked) and assert_no_duplicate_phones() no longer refuses a file
with a repeated number. find_duplicate_phones() / scan_file() still REPORT repeats (read-only). Set it back to True to
restore the 2026-10-20 first-row-wins behaviour.

Read-only CLI:  python dialer_phone_dedupe.py --scan FILE [FILE ...]   (csv or xlsx; reports, writes nothing)
"""
from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

VERSION = "2026-11-10-nodedupe"

# 2026-11-10 Owner: raw rows go to the dialers (Ops Agent dedupes on her end). True = old first-row-wins phone dedupe.
PHONE_DEDUPE_ENABLED = False

_PHONE_HEADER = re.compile(r"phone|mobile|cell|telephone|^tel(\b|_|\s)|^tel$", re.I)
_NOT_PHONE_HEADER = re.compile(r"dialed|ext(ension)?\b|type|status|count|valid|verified|carrier|dnc", re.I)
_EXCEL_FLOAT = re.compile(r"^\s*(\d+)\.0+\s*$")

ACTION_REMOVED = "removed row"
ACTION_CLEARED = "blanked repeated number"


class DuplicatePhoneError(RuntimeError):
    """Raised when a dialer file still has the same phone number twice. The upload/export must not go ahead."""


def normalize_phone(value: Any) -> str:
    """10-digit US number as digits, or '' when blank/invalid."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, float):
        if value != value or not value.is_integer():  # NaN or a real fraction
            return ""
        value = int(value)
    text = str(value)
    m = _EXCEL_FLOAT.match(text)
    if m:
        text = m.group(1)
    digits = re.sub(r"\D", "", text)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def phone_columns(headers: Iterable[Any], explicit: Sequence[str] | None = None) -> list[str]:
    """Phone columns in file order. `explicit` (when given) wins; otherwise headers like phone/Mobile/AlternatePhone."""
    hs = [str(h) for h in headers if h is not None]
    if explicit:
        want = [str(e) for e in explicit]
        return [h for h in want if h in hs]
    return [h for h in hs if _PHONE_HEADER.search(h.strip()) and not _NOT_PHONE_HEADER.search(h.strip())]


@dataclass
class DedupeResult:
    rows: list[dict]
    removed: list[dict] = field(default_factory=list)
    phone_columns: list[str] = field(default_factory=list)
    rows_in: int = 0
    disabled: bool = False   # 2026-11-10: True when PHONE_DEDUPE_ENABLED is False (raw rows, nothing removed)

    @property
    def removed_rows(self) -> int:
        return sum(1 for r in self.removed if r["action"] == ACTION_REMOVED)

    @property
    def cleared_cells(self) -> int:
        return sum(1 for r in self.removed if r["action"] == ACTION_CLEARED)

    @property
    def duplicate_numbers(self) -> int:
        return len({r["phone"] for r in self.removed})

    def summary(self) -> str:
        if self.disabled:
            left = sum(k - 1 for k in find_duplicate_phones(self.rows, self.phone_columns).values()) if self.phone_columns else 0
            return (f"phone dedupe OFF (raw rows, Ops Agent dedupes): {self.rows_in:,} rows kept, nothing removed"
                    + (f"; {left:,} repeated phone occurrence(s) left in on purpose" if left else ""))
        if not self.removed:
            return f"phone dedupe: 0 duplicate phone numbers ({self.rows_in:,} rows checked)"
        txt = (f"phone dedupe: {self.removed_rows:,} row(s) removed for a repeated phone number "
               f"({self.duplicate_numbers:,} number(s)); {len(self.rows):,} of {self.rows_in:,} rows kept")
        if self.cleared_cells:
            txt += f"; {self.cleared_cells:,} repeated number(s) blanked in a second phone column"
        return txt


def dedupe_rows(rows: Sequence[dict], headers: Sequence[str] | None = None, phone_cols: Sequence[str] | None = None,
                *, row_numbers: Sequence[Any] | None = None, row_number_start: int = 2,
                id_key: str | None = None) -> DedupeResult:
    """First row wins (existing order). Input dicts are never changed; blanked rows are copies.
    phone_cols: the phone columns, primary first (default: detected from headers).
    row_numbers: the sheet/file row number of each row for the report (default row_number_start + index).
    id_key: a column (e.g. QuoteId) whose value of the KEPT row is recorded next to each removed one."""
    rows = list(rows)
    if headers is None:
        headers = list(rows[0].keys()) if rows else []
    cols = [str(c) for c in phone_cols] if phone_cols else phone_columns(headers)
    if not PHONE_DEDUPE_ENABLED:   # 2026-11-10 Owner: raw rows - nothing removed, nothing blanked
        return DedupeResult(rows=rows, removed=[], phone_columns=list(cols), rows_in=len(rows), disabled=True)
    ids: dict[str, Any] = {}  # normalized number -> id of the row that kept it
    seen: dict[str, Any] = {}  # normalized number -> row number that kept it
    kept: list[dict] = []
    removed: list[dict] = []
    for i, row in enumerate(rows):
        rn = row_numbers[i] if row_numbers is not None and i < len(row_numbers) else row_number_start + i
        nums = [(c, normalize_phone(row.get(c))) for c in cols]
        valid = [(c, n) for c, n in nums if n]
        if not valid:
            kept.append(row)
            continue
        primary_col, primary = nums[0] if nums else ("", "")
        if primary and primary in seen:
            removed.append({"action": ACTION_REMOVED, "row_number": rn, "column": primary_col, "phone": primary,
                            "kept_row_number": seen[primary], "kept_id": ids.get(primary, ""), "row": row})
            continue
        new_here = {}
        to_clear = []
        for c, n in valid:
            if n in seen or n in new_here:
                to_clear.append((c, n, seen.get(n, new_here.get(n))))
                if n not in ids and id_key:
                    ids[n] = str(row.get(id_key, "") or "").strip()
            else:
                new_here[n] = rn
        if not new_here:
            c, n, first = to_clear[0]
            removed.append({"action": ACTION_REMOVED, "row_number": rn, "column": c, "phone": n,
                            "kept_row_number": first, "kept_id": ids.get(n, ""), "row": row})
            continue
        out = row
        if to_clear:
            out = dict(row)
            for c, n, first in to_clear:
                out[c] = ""
                removed.append({"action": ACTION_CLEARED, "row_number": rn, "column": c, "phone": n,
                                "kept_row_number": first, "kept_id": ids.get(n, ""), "row": row})
        seen.update(new_here)
        if id_key:
            for n in new_here:
                ids[n] = str(row.get(id_key, "") or "").strip()
        kept.append(out)
    return DedupeResult(rows=kept, removed=removed, phone_columns=list(cols), rows_in=len(rows))


def find_duplicate_phones(rows: Iterable[dict], phone_cols: Sequence[str]) -> dict[str, int]:
    """normalized number -> how many times it appears across every phone column of every row (only numbers seen 2+)."""
    counts: dict[str, int] = {}
    for row in rows:
        for c in phone_cols:
            n = normalize_phone(row.get(c))
            if n:
                counts[n] = counts.get(n, 0) + 1
    return {n: k for n, k in counts.items() if k > 1}


def assert_no_duplicate_phones(rows: Iterable[dict], phone_cols: Sequence[str], where: str = "dialer file") -> None:
    """Final gate: raises DuplicatePhoneError if any number still appears twice. Nothing may be uploaded after it.
    2026-11-10: a no-op while PHONE_DEDUPE_ENABLED is False (raw rows are sent on purpose)."""
    if not PHONE_DEDUPE_ENABLED:
        return
    rows = list(rows)
    if not phone_cols:
        raise DuplicatePhoneError(f"{where}: no phone column found - cannot prove the file has no duplicate numbers")
    d = find_duplicate_phones(rows, phone_cols)
    if d:
        sample = ", ".join(f"...{n[-4:]} x{k}" for n, k in list(d.items())[:5])
        raise DuplicatePhoneError(f"{where}: {len(d)} phone number(s) still appear more than once ({sample}). "
                                  f"Refusing to upload/export.")


def removed_csv_headers(headers: Sequence[str]) -> list[str]:
    return ["Dedupe Action", "Row", "Phone Column", "Phone (normalized)", "Same Number As Row", "Kept Row Id"] + list(headers)


def write_removed_csv(path: Path | str, result: DedupeResult, headers: Sequence[str]) -> Path | None:
    """Sidecar CSV of every removed row / blanked cell (None when nothing was removed). Local file only."""
    if not result.removed:
        return None
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(removed_csv_headers(headers))
        for r in result.removed:
            w.writerow([r["action"], r["row_number"], r["column"], r["phone"], r["kept_row_number"], r.get("kept_id", "")]
                       + [r["row"].get(h, "") for h in headers])
    return p


def removed_sidecar_path(out_path: Path | str) -> Path:
    """<folder>/_dialer_dedupe/<file stem> - phone duplicates removed.csv  (kept out of the upload folder itself)."""
    p = Path(out_path)
    return p.parent / "_dialer_dedupe" / f"{p.stem} - phone duplicates removed.csv"


# ----------------------------------------------------------------------------- read-only file helpers
def read_table(path: Path | str) -> tuple[list[str], list[dict]]:
    """Read a csv (utf-8-sig, falls back to cp1252) or the first sheet of an xlsx, read-only."""
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        wb = load_workbook(p, read_only=True, data_only=True)
        try:
            ws = wb.worksheets[0]
            it = ws.iter_rows(values_only=True)
            head = [("" if h is None else str(h).strip()) for h in (next(it, None) or [])]
            rows = []
            for raw in it:
                if raw is None or not any(v is not None and str(v).strip() for v in raw):
                    continue
                rows.append({head[i]: ("" if i >= len(raw) or raw[i] is None else raw[i]) for i in range(len(head))})
            return head, rows
        finally:
            wb.close()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            with p.open(newline="", encoding=enc) as fh:
                rd = csv.DictReader(fh)
                rows = [r for r in rd if any(str(v or "").strip() for v in r.values())]
                return [h for h in (rd.fieldnames or [])], rows
        except UnicodeDecodeError:
            continue
    raise ValueError(f"cannot read {p}")


def scan_file(path: Path | str, phone_cols: Sequence[str] | None = None) -> dict:
    """Read-only report for one file: how many duplicate numbers and how many rows the dedupe would remove."""
    head, rows = read_table(path)
    cols = phone_columns(head, phone_cols)
    res = dedupe_rows(rows, head, cols)
    dups = find_duplicate_phones(rows, cols)
    return {"file": str(path), "rows": len(rows), "phone_columns": cols, "duplicate_numbers": len(dups),
            "extra_occurrences": sum(k - 1 for k in dups.values()), "rows_removed": res.removed_rows,
            "cells_blanked": res.cleared_cells, "rows_after": len(res.rows), "dedupe_enabled": PHONE_DEDUPE_ENABLED}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "--scan":
        print(__doc__)
        return 2
    for f in argv[1:]:
        try:
            r = scan_file(f)
            print(f"{r['duplicate_numbers']:>5} dup numbers | {r['rows_removed']:>5} rows would be removed | "
                  f"{r['rows']:>6} rows | cols={','.join(r['phone_columns']) or '-'} | {f}")
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR {f}: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
