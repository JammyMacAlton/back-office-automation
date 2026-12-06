"""Input-list thresholds shared by the weekday chain (chain.py) and the weekend profile (weekend.py), 2026-10-15.
Pure helpers, stdlib only. No Excel, no Chrome, no network, and it never imports chain.py (callers raise ChainStop).

What it decides for one exported list (CSV the bot will read):
  STOP     rows below the floor, rows above the ceiling, too many rejected rows (max_reject_share)
  WARNING  the row count is more than drift_warn_share (default 15 %) away from the LAST GOOD run's count (never stops)"""
from __future__ import annotations

import csv
import json
import os
import tempfile
from pathlib import Path

LAST_GOOD_NAME = "last_good_counts.json"
DEFAULT_DRIFT = 0.15


# ----------------------------------------------------------------------------- last good run
def _csv_rows(p: Path) -> int:
    with p.open(newline="", encoding="utf-8-sig", errors="replace") as fh:
        return max(0, sum(1 for _ in csv.reader(fh)) - 1)


def seed_from_exports(export_dir: Path, csv_name: str, exclude_dir: Path | None = None) -> dict | None:
    """No state file yet: use the newest earlier export of the same list (never today's own run folder)."""
    prefix = str(csv_name).split("{")[0]
    if not prefix or not Path(export_dir).is_dir():
        return None
    skip = Path(exclude_dir).resolve() if exclude_dir else None
    for d in sorted((x for x in Path(export_dir).iterdir() if x.is_dir()), key=lambda x: x.name, reverse=True):
        if skip is not None and d.resolve() == skip:
            continue
        files = [f for f in d.glob(prefix + "*.csv") if not f.stem.endswith("_raw") and "_REJECTED" not in f.name]
        if files:
            f = max(files, key=lambda x: x.stat().st_mtime)
            try:
                n = _csv_rows(f)
            except OSError:
                continue
            if n > 0:
                return {"rows": n, "source": f"export {d.name}/{f.name}"}
    return None


def load_last_good(state_dir: Path, export_dir: Path, step: dict, exclude_dir: Path | None = None) -> dict | None:
    try:
        data = json.loads((Path(state_dir) / LAST_GOOD_NAME).read_text(encoding="utf-8"))
        e = data.get(step["id"])
        if isinstance(e, dict) and int(e.get("rows") or 0) > 0:
            return {"rows": int(e["rows"]), "source": f"last good run {e.get('saved', '?')} ({e.get('run_id', '?')})"}
    except Exception:  # noqa: BLE001
        pass
    try:
        return seed_from_exports(export_dir, step.get("csv_name", ""), exclude_dir)
    except Exception:  # noqa: BLE001
        return None


def save_last_good(state_dir: Path, step: dict, rows: int, run_id: str | None, saved: str) -> None:
    """Record this list's row count as the new 'last good'. temp-then-replace; never raises."""
    try:
        p = Path(state_dir) / LAST_GOOD_NAME
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:  # noqa: BLE001
            data = {}
        data[step["id"]] = {"rows": int(rows), "run_id": run_id or "", "saved": saved, "sheet": step.get("sheet")}
        fd, tmp = tempfile.mkstemp(prefix=".lg_", suffix=".tmp", dir=str(p.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, p)
    except Exception:  # noqa: BLE001
        pass


# ----------------------------------------------------------------------------- the rules
def nonprivatecompany2_rejects(rej_csv: str | None, ignore_prefixes: list[str]) -> int | None:
    """Rejected rows whose reasons are NOT all in ignore_prefixes (e.g. 'PrivateCompany2 loan' hits, which the separate 5 % check owns).
    None when the file cannot be read (caller then falls back to the total)."""
    if not rej_csv or not Path(rej_csv).is_file():
        return None
    n = 0
    try:
        with Path(rej_csv).open(newline="", encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                parts = [w.strip() for w in str(r.get("Reject Reason") or "").split("; ") if w.strip()]
                if not parts or any(not any(w.startswith(p) for p in ignore_prefixes) for w in parts):
                    n += 1
    except OSError:
        return None
    return n


def evaluate(ic: dict, rows: int, rej: int, last_rows: int | None, share_rej: int | None = None) -> tuple[list[str], list[str], float]:
    """-> (stop problems, warnings, reject share used). share_rej = the reject count that counts toward max_reject_share
    (defaults to all rejects)."""
    problems: list[str] = []
    warnings: list[str] = []
    total = rows + rej
    sr = rej if share_rej is None else share_rej
    share = (sr / total) if total else 0.0
    if rows < int(ic.get("min_rows", 1)):
        problems.append(f"only {rows:,} usable rows (minimum {int(ic.get('min_rows', 1)):,})")
    if ic.get("max_rows") and rows > int(ic["max_rows"]):
        problems.append(f"{rows:,} rows is above the {int(ic['max_rows']):,}-row ceiling (wrong sheet or unfiltered list?)")
    ms = ic.get("max_reject_share")
    if ms is not None and total and share > float(ms):
        problems.append(f"{sr:,} of {total:,} rows rejected ({share:.1%}) is above the {float(ms):.0%} stop limit "
                        f"(a column is probably wrong)")
    dw = ic.get("drift_warn_share", DEFAULT_DRIFT)
    if dw is not None and last_rows and last_rows > 0:
        drift = (rows - last_rows) / last_rows
        if abs(drift) > float(dw):
            warnings.append(f"{rows:,} rows is {drift:+.1%} vs the last good run's {last_rows:,} rows "
                            f"(warning limit {float(dw):.0%}) - not a stop, but look at the list")
    return problems, warnings, share

