"""Pre-flight CSV/XLSX scan — warn on mass-scale input problems before a bot run."""

from __future__ import annotations

import csv
import json
import re
import socket
from collections import Counter
from pathlib import Path
from typing import Any, Callable

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

SCI_NOTATION_RE = re.compile(r"\d+[.\d]*[eE][+-]?\d+")
WORK_LOG_INDEX = "Results/Work Log/System/index.json"
HISTORY_RUNS = 5
HISTORY_RATIO = 3.0
SCI_WARN_RATIO = 0.05
BLANK_WARN_RATIO = 0.10
DUPE_WARN_RATIO = 0.20
FILENAME_WARN_TERMS = ("mass", "full export", "all active", "entire")


def _work_log_path() -> Path:
    return hub_root() / WORK_LOG_INDEX


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _normalize_header(name: str) -> str:
    return re.sub(r"[\s_]+", " ", (name or "").strip().lower())


def _header_map(fieldnames: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not fieldnames:
        return out
    for raw in fieldnames:
        key = _normalize_header(raw)
        if key and key not in out:
            out[key] = raw
    return out


def _resolve_columns(hmap: dict[str, str], names: list[str]) -> str | None:
    for name in names:
        key = _normalize_header(name)
        if key in hmap:
            return hmap[key]
    return None


def _is_sci_notation(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return False
    return bool(SCI_NOTATION_RE.search(text))


def _read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("CSV file has no header row")
        rows = [dict(row) for row in reader]
        return list(reader.fieldnames), rows


def work_log_row_stats(bot_name: str, *, limit: int = HISTORY_RUNS) -> dict[str, int | float]:
    """Median/max row counts for this bot on this machine from Work Log."""
    index_path = _work_log_path()
    if not index_path.is_file():
        return {"count": 0, "median": 0, "max": 0}
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"count": 0, "median": 0, "max": 0}
    host = _hostname()
    counts: list[int] = []
    for entry in data.get("runs") or []:
        if str(entry.get("bot") or "") != bot_name:
            continue
        run_id = str(entry.get("run_id") or "")
        if host and f"__{host}" not in run_id and "__" in run_id:
            continue
        try:
            counts.append(int(entry.get("rows_total") or 0))
        except (TypeError, ValueError):
            continue
    if not counts:
        for entry in data.get("runs") or []:
            if str(entry.get("bot") or "") != bot_name:
                continue
            try:
                counts.append(int(entry.get("rows_total") or 0))
            except (TypeError, ValueError):
                continue
    counts = sorted(n for n in counts if n > 0)[-limit:]
    if not counts:
        return {"count": 0, "median": 0, "max": 0}
    mid = counts[len(counts) // 2]
    return {"count": len(counts), "median": mid, "max": max(counts)}


def _filename_warnings(path: Path, cfg: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    stem = path.stem.lower()
    for term in cfg.get("filename_warn_terms") or FILENAME_WARN_TERMS:
        if term in stem:
            warnings.append(
                f'Filename contains "{term}" — often a full export, not a daily batch file.'
            )
            break
    for hint in cfg.get("filename_hints") or []:
        if not isinstance(hint, dict):
            continue
        pattern = str(hint.get("pattern") or "").lower()
        if pattern and pattern in stem:
            msg = str(hint.get("warn") or "").strip()
            if msg:
                warnings.append(msg)
    return warnings


def scan_table(
    fieldnames: list[str],
    rows: list[dict[str, str]],
    *,
    bot_name: str,
    cfg: dict[str, Any],
    path: Path | None = None,
) -> dict[str, Any]:
    """Scan parsed CSV rows for mass-scale problems."""
    warnings: list[str] = []
    errors: list[str] = []
    row_count = len(rows)
    hmap = _header_map(fieldnames)
    dup_rows = 0

    required = [str(c) for c in (cfg.get("required_columns") or [])]
    id_cols = [str(c) for c in (cfg.get("id_columns") or [])]
    if not id_cols:
        id_cols = [str(c) for c in (cfg.get("id_column_aliases") or [])]

    missing_headers = [
        col for col in required if _resolve_columns(hmap, [col]) is None
    ]
    if missing_headers:
        errors.append(
            "Missing required column(s): "
            + ", ".join(missing_headers)
            + f". Found: {', '.join(fieldnames[:12])}"
            + ("…" if len(fieldnames) > 12 else "")
        )
        return {
            "ok": False,
            "row_count": row_count,
            "warnings": warnings,
            "errors": errors,
            "stats": {},
        }

    if row_count == 0:
        errors.append("CSV has no data rows.")
        return {
            "ok": False,
            "row_count": 0,
            "warnings": warnings,
            "errors": errors,
            "stats": {},
        }

    warn_above = cfg.get("warn_above_rows")
    if warn_above is not None:
        try:
            cap = int(warn_above)
            if row_count > cap:
                warnings.append(
                    f"{row_count:,} rows exceeds the usual batch size for {bot_name} "
                    f"(warn above {cap:,}). Wrong file?"
                )
        except (TypeError, ValueError):
            pass

    if cfg.get("history_compare", True):
        hist = work_log_row_stats(bot_name)
        median = int(hist.get("median") or 0)
        ratio = float(cfg.get("history_ratio") or HISTORY_RATIO)
        if median > 0 and row_count > median * ratio:
            mult = row_count / median
            warnings.append(
                f"{row_count:,} rows is {mult:.0f}× your recent {bot_name} average "
                f"({median:,} rows, max {int(hist.get('max') or 0):,}). Wrong file?"
            )

    if path is not None:
        warnings.extend(_filename_warnings(path, cfg))

    sci_cols = [_resolve_columns(hmap, [c]) for c in id_cols]
    sci_cols = [c for c in sci_cols if c]
    sci_hits = 0
    blank_hits: Counter[str] = Counter()
    id_key = sci_cols[0] if sci_cols else None
    id_values: list[str] = []

    for row in rows:
        for col in sci_cols:
            if _is_sci_notation(str(row.get(col, "") or "")):
                sci_hits += 1
                break
        for col in required:
            resolved = _resolve_columns(hmap, [col])
            if resolved and not str(row.get(resolved, "") or "").strip():
                blank_hits[col] += 1
        if id_key:
            val = str(row.get(id_key, "") or "").strip()
            if val:
                id_values.append(val)

    if row_count and sci_hits / row_count >= SCI_WARN_RATIO:
        warnings.append(
            f"Scientific notation in ID column on {sci_hits:,}/{row_count:,} rows "
            f"({100 * sci_hits / row_count:.0f}%) — Excel may have corrupted IDs."
        )

    for col, n in blank_hits.most_common(3):
        if n / row_count >= BLANK_WARN_RATIO:
            warnings.append(
                f'Column "{col}" is blank on {n:,}/{row_count:,} rows '
                f"({100 * n / row_count:.0f}%)."
            )

    if id_values:
        counts = Counter(id_values)
        dup_rows = sum(c for c in counts.values() if c > 1)
        if dup_rows / row_count >= DUPE_WARN_RATIO:
            warnings.append(
                f"Duplicate IDs on {dup_rows:,}/{row_count:,} rows "
                f"({100 * dup_rows / row_count:.0f}%) — merged export or wrong file?"
            )

    stats = {
        "scientific_notation_rows": sci_hits,
        "blank_required": dict(blank_hits),
        "duplicate_id_rows": dup_rows if id_values else 0,
    }
    return {
        "ok": True,
        "row_count": row_count,
        "warnings": warnings,
        "errors": errors,
        "stats": stats,
    }


def scan_file(
    path: Path,
    *,
    bot_id: str,
    bot_name: str,
    manifest: dict[str, Any],
    row_parser: Callable[[Path], tuple[list[str], list[dict[str, str]]]] | None = None,
) -> dict[str, Any]:
    """Full-file scan using manifest input_scan config."""
    path = Path(path)
    if not path.is_file():
        return {
            "ok": False,
            "row_count": 0,
            "warnings": [],
            "errors": [f"CSV not found: {path}"],
            "stats": {},
        }
    cfg = dict(manifest.get("input_scan") or {})
    if cfg.get("enabled") is False:
        return {"ok": True, "row_count": 0, "warnings": [], "errors": [], "stats": {}}

    suffix = path.suffix.lower()
    if suffix not in {".csv", ".txt"}:
        return {
            "ok": True,
            "row_count": 0,
            "warnings": [],
            "errors": [],
            "stats": {},
            "skipped": "non-csv",
        }

    try:
        if row_parser is not None:
            fieldnames, rows = row_parser(path)
        else:
            fieldnames, rows = _read_csv_rows(path)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "row_count": 0,
            "warnings": [],
            "errors": [str(exc)],
            "stats": {},
        }

    result = scan_table(
        fieldnames,
        rows,
        bot_name=bot_name or bot_id,
        cfg=cfg,
        path=path,
    )
    result["bot_id"] = bot_id
    result["bot_name"] = bot_name
    return result


def merge_scan_results(*parts: dict[str, Any]) -> dict[str, Any]:
    """Merge adapter-specific scan with shared scan."""
    out: dict[str, Any] = {
        "ok": True,
        "row_count": 0,
        "warnings": [],
        "errors": [],
        "stats": {},
    }
    for part in parts:
        if not part:
            continue
        if not part.get("ok", True):
            out["ok"] = False
        out["row_count"] = max(
            int(out.get("row_count") or 0), int(part.get("row_count") or 0)
        )
        out["warnings"].extend(list(part.get("warnings") or []))
        out["errors"].extend(list(part.get("errors") or []))
        stats = part.get("stats") or {}
        if isinstance(stats, dict):
            out["stats"].update(stats)
    seen: set[str] = set()
    uniq_warn: list[str] = []
    for w in out["warnings"]:
        if w not in seen:
            seen.add(w)
            uniq_warn.append(w)
    out["warnings"] = uniq_warn
    seen_err: set[str] = set()
    uniq_err: list[str] = []
    for e in out["errors"]:
        if e not in seen_err:
            seen_err.add(e)
            uniq_err.append(e)
    out["errors"] = uniq_err
    return out
