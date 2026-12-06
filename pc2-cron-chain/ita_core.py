"""
Inception Transaction Auth (ITA) update - pure planning/verification logic (stdlib only, no Excel).

Owner's rule (2026-10-08):
  cutoff = (LAST date (date part) in 'Inception Transaction Auth'!E) minus 1 day   (changed 2026-10-14: yesterday + today,
           same window as the refresh bot's daily ITA step; or an explicit override date, e.g. 2026-10-03)
  delete ONLY the Inception rows with E date >= cutoff  -> must be ONE contiguous block at the bottom (else refuse)
  paste every PrivateCompany8 Trans row (A:P values) with PaymentDate date >= cutoff and <= today, under the kept rows
  fill Inception Q (its own formula, unchanged) from the last kept Q row down to the new last row; clear Q below
Everything here works on plain Python lists so it can be unit-tested without Excel.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

EXCEL_MAX_ROWS = 1_048_576
OA_EPOCH = date(1899, 12, 30)


class ItaRefuse(Exception):
    """A safety rule failed - nothing may be written."""


def oa_day(v) -> int | None:
    """Excel serial (Value2 float/int) -> whole day number. None for blanks/text/errors."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        if v < 1 or v > 2958465:  # Excel error codes come back as large negative ints
            return None
        return int(v // 1)
    return None


def day_to_iso(d: int) -> str:
    return (OA_EPOCH + timedelta(days=int(d))).isoformat()


def iso_to_day(s: str) -> int:
    return (datetime.strptime(s.strip()[:10], "%Y-%m-%d").date() - OA_EPOCH).days


def today_day(now: datetime | None = None) -> int:
    return ((now or datetime.now()).date() - OA_EPOCH).days


@dataclass
class ItaPlan:
    cutoff: int
    cutoff_source: str                 # "last date in Inception E" | "override ..."
    inc_last_row: int                  # last data row of Inception before the update
    keep_last_row: int                 # last row kept (Q fill source row)
    delete_first_row: int | None       # first row of the delete block (None = nothing to delete)
    delete_count: int
    delete_per_day: dict = field(default_factory=dict)
    paste_rows: list = field(default_factory=list)   # A:P tuples, sorted ascending by E
    paste_per_day: dict = field(default_factory=dict)
    paste_first_row: int = 0
    new_last_row: int = 0
    rows_left_to_limit: int = 0
    q_fill: tuple = (0, 0)             # (from_row, to_row)  FillDown from the first row
    skipped_future: int = 0
    aut_rows_before_cutoff: int = 0

    def summary_lines(self) -> list[str]:
        dl = ", ".join(f"{day_to_iso(d)[5:]}={n}" for d, n in sorted(self.delete_per_day.items())) or "none"
        pl = ", ".join(f"{day_to_iso(d)[5:]}={n}" for d, n in sorted(self.paste_per_day.items())) or "none"
        out = [
            f"Cutoff date: {day_to_iso(self.cutoff)} ({self.cutoff_source})",
            f"Inception now ends at row {self.inc_last_row:,}; keep rows 2..{self.keep_last_row:,}",
        ]
        if self.delete_count:
            out.append(f"DELETE {self.delete_count:,} Inception row(s): rows {self.delete_first_row:,}..{self.inc_last_row:,} "
                       f"(one contiguous block)  per date: {dl}")
        else:
            out.append("DELETE nothing (no Inception rows on/after the cutoff)")
        out.append(f"PASTE {len(self.paste_rows):,} PrivateCompany8 Trans row(s) A:P at rows {self.paste_first_row:,}..{self.new_last_row:,}"
                   f"  per date: {pl}")
        if self.aut_rows_before_cutoff:
            out.append(f"   ({self.aut_rows_before_cutoff:,} PrivateCompany8 rows are before the cutoff - not pasted)")
        if self.skipped_future:
            out.append(f"   ({self.skipped_future:,} PrivateCompany8 rows dated after today - not pasted)")
        out.append(f"New last row {self.new_last_row:,}; {self.rows_left_to_limit:,} rows left before Excel's limit")
        out.append(f"Q fill: FillDown Q{self.q_fill[0]:,} -> Q{self.q_fill[0]:,}:Q{self.q_fill[1]:,}; clear any Q below row {self.new_last_row:,}")
        return out


def check_headers(inc_hdr: list, aut_hdr: list) -> None:
    a = [str(x or "").strip() for x in inc_hdr[:16]]
    b = [str(x or "").strip() for x in aut_hdr[:16]]
    if a != b:
        diffs = [f"{chr(65 + i)}: '{x}' vs '{y}'" for i, (x, y) in enumerate(zip(a, b)) if x != y]
        raise ItaRefuse("A1:P1 headers differ between Inception Transaction Auth and PrivateCompany8 Trans: " + "; ".join(diffs))


def build_plan(inc_e: list, aut_rows: list, *, override_cutoff: int | None = None, override_label: str = "",
               today: int | None = None, first_data_row: int = 2, max_rows: int = EXCEL_MAX_ROWS) -> ItaPlan:
    """inc_e = Inception E values for rows first_data_row..last (Value2). aut_rows = PrivateCompany8 A:P tuples (rows 2..last)."""
    if not inc_e:
        raise ItaRefuse("Inception Transaction Auth has no data rows")
    today = today_day() if today is None else today
    days = [oa_day(v) for v in inc_e]
    inc_last_row = first_data_row + len(inc_e) - 1
    valid = [d for d in days if d is not None]
    if not valid:
        raise ItaRefuse("Inception column E has no dates")
    if override_cutoff is not None:
        cutoff, src = int(override_cutoff), f"override {override_label or day_to_iso(override_cutoff)}"
    else:
        # Owner 2026-10-14: same window as the refresh bot's daily ITA step = delete yesterday + today, then re-add.
        cutoff, src = max(valid) - 1, "last date in Inception E (%s) minus 1 day" % day_to_iso(max(valid))

    # --- delete block: every row with day >= cutoff must be one contiguous block reaching the last row
    idx = [i for i, d in enumerate(days) if d is not None and d >= cutoff]
    if idx:
        first = idx[0]
        block = days[first:]
        bad = [first + j for j, d in enumerate(block) if d is None or d < cutoff]
        if bad:
            r = first_data_row + bad[0]
            raise ItaRefuse(f"rows dated on/after {day_to_iso(cutoff)} are NOT one block at the bottom "
                            f"(row {r:,} inside the block has E={inc_e[bad[0]]!r}); sheet not sorted - refusing")
        delete_first_row = first_data_row + first
        delete_count = len(block)
        delete_per_day = dict(Counter(block))
    else:
        delete_first_row, delete_count, delete_per_day = None, 0, {}
    keep_last_row = (delete_first_row - 1) if delete_first_row else inc_last_row
    if keep_last_row < first_data_row:
        raise ItaRefuse("the delete block would remove EVERY Inception row (and the Q formula in row 2) - refusing")

    # --- rows to paste from PrivateCompany8 Trans
    aut_days = []
    for i, r in enumerate(aut_rows):
        if r is None or all(v in (None, "") for v in r[:16]):
            continue
        d = oa_day(r[4])
        if d is None:
            raise ItaRefuse(f"PrivateCompany8 Trans row {i + 2:,} has no usable PaymentDate (E={r[4]!r}) - refusing")
        aut_days.append((d, i, r))
    if not aut_days:
        raise ItaRefuse("PrivateCompany8 Trans has no data rows")
    aut_min = min(d for d, _, _ in aut_days)
    if cutoff < aut_min:
        raise ItaRefuse(f"cutoff {day_to_iso(cutoff)} is before PrivateCompany8 Trans' first date {day_to_iso(aut_min)}: "
                        f"deleting would lose Inception rows PrivateCompany8 cannot replace - refusing")
    before = sum(1 for d, _, _ in aut_days if d < cutoff)
    future = sum(1 for d, _, _ in aut_days if d > today)
    sel = [(r[4], i, tuple(r[:16])) for d, i, r in aut_days if cutoff <= d <= today]
    sel.sort(key=lambda t: (t[0], t[1]))  # keep Inception sorted ascending by E (stable)
    paste = [t[2] for t in sel]
    if not paste:
        raise ItaRefuse(f"no PrivateCompany8 Trans rows dated {day_to_iso(cutoff)}..{day_to_iso(today)} - nothing to paste (refusing to only delete)")
    paste_per_day = dict(Counter(oa_day(r[4]) for r in paste))
    missing = sorted(set(delete_per_day) - set(paste_per_day))
    if missing:
        raise ItaRefuse("PrivateCompany8 Trans has NO rows for date(s) that would be deleted from Inception: "
                        + ", ".join(day_to_iso(d) for d in missing) + " - refusing")
    paste_first = keep_last_row + 1
    new_last = keep_last_row + len(paste)
    if new_last > max_rows:
        raise ItaRefuse(f"new last row {new_last:,} would pass Excel's {max_rows:,}-row limit - refusing")
    return ItaPlan(cutoff=cutoff, cutoff_source=src, inc_last_row=inc_last_row, keep_last_row=keep_last_row,
                   delete_first_row=delete_first_row, delete_count=delete_count, delete_per_day=delete_per_day,
                   paste_rows=paste, paste_per_day=paste_per_day, paste_first_row=paste_first, new_last_row=new_last,
                   rows_left_to_limit=max_rows - new_last, q_fill=(keep_last_row, new_last),
                   skipped_future=future, aut_rows_before_cutoff=before)


_NEEDS_TEXT_PREFIX = re.compile(r"^\s*([=+\-@']|[\d$.(]|true\s*$|false\s*$)", re.I)


def excel_cell(v):
    """Value to write via Value2 so Excel keeps it EXACTLY as PrivateCompany8 Trans has it.
    Text that Excel would turn into a number/date/boolean (leading zeros, '10/8', 'TRUE') or a formula ('=...')
    gets a leading apostrophe (stored as text; Value2 reads back without it). Numbers/None pass through."""
    if isinstance(v, str) and v and _NEEDS_TEXT_PREFIX.match(v):
        return "'" + v
    return v


def same_cell(a, b) -> bool:
    if a in (None, "") and b in (None, ""):
        return True
    return a == b


def chunks(first_row: int, rows: list, size: int = 5000):
    """Yield (row_from, row_to, block) for pasting in ~size-row pieces."""
    for k in range(0, len(rows), size):
        blk = rows[k:k + size]
        yield first_row + k, first_row + k + len(blk) - 1, blk


_CELL = re.compile(r"(\$?[A-Z]{1,3}\$?)(\d+)")


def formula_pattern(f: str, row: int) -> str:
    """'=IF(..M2..A2)' at row 2 -> '=IF(..M{r}..A{r})' so formulas on different rows can be compared."""
    return _CELL.sub(lambda m: m.group(1) + ("{r}" if int(m.group(2)) == row else m.group(2)), str(f))


def verify_after(plan: ItaPlan, e_after: list, ap_after: list, q2_before: str, q2_after: str,
                 q_last_formula: str, q_below_value, q_last_row_after: int) -> list[str]:
    """Return a list of problems (empty = OK).
    e_after   = Inception E values for rows keep_last_row+1 .. new_last_row+5 (after the write)
    ap_after  = Inception A:P tuples for the pasted rows (read back)"""
    probs = []
    got = Counter(d for d in (oa_day(v) for v in e_after[:len(plan.paste_rows)]) if d is not None)
    for d, n in plan.paste_per_day.items():
        if got.get(d, 0) != n:
            probs.append(f"date {day_to_iso(d)}: Inception has {got.get(d, 0)} row(s), PrivateCompany8 has {n}")
    tail = [v for v in e_after[len(plan.paste_rows):] if v not in (None, "")]
    if tail:
        probs.append(f"{len(tail)} non-empty E cell(s) below the new last row {plan.new_last_row:,}")
    if len(ap_after) != len(plan.paste_rows):
        probs.append(f"read back {len(ap_after)} pasted rows, expected {len(plan.paste_rows)}")
    else:
        for i, (a, b) in enumerate(zip(ap_after, plan.paste_rows)):
            if not all(same_cell(x, y) for x, y in zip(tuple(a[:16]), tuple(b[:16]))):
                probs.append(f"pasted row {plan.paste_first_row + i:,} differs from PrivateCompany8 data")
                break
    if q2_after != q2_before:
        probs.append(f"Q2 formula changed: {q2_before!r} -> {q2_after!r}")
    if formula_pattern(q_last_formula, plan.new_last_row) != formula_pattern(q2_before, 2):
        probs.append(f"Q{plan.new_last_row:,} formula {q_last_formula!r} does not match the Q2 pattern")
    if q_below_value not in (None, ""):
        probs.append(f"Q{plan.new_last_row + 1:,} is not empty after the trim")
    if q_last_row_after != plan.new_last_row:
        probs.append(f"Q ends at row {q_last_row_after:,}, expected {plan.new_last_row:,}")
    return probs
