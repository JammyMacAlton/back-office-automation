#!/usr/bin/env python3
"""
PC2 Cron Chain - RESULTS HISTORY (2026-10-28, Owner: "keep the cron history ... how many collections we took, the amounts vs declines etc").

One CSV row per live run per step in  state\\results_history.csv  so the panel's "Results" tab can show trends over the days:
  chain              one row per run (result + error) - also a "NO RUN" marker for a day the chain did not start (backfill only)
  privatecompany2_collection   Captured count / $ vs Declined ...      auth_inhouse_cron / auth_cron   Processed count / $ vs Declined ...
  privatecompany2_mailin       E2 Mail-In posted count / $  (shown SEPARATELY - it posts Auth Cron payments into PrivateCompany2, never added to "Collected")

Counts come from the chain's own status (each bot's counters); $ = sum of the 'amount' column of that bot's *_COMPLETE_*.csv by status.
Written by chain.py / weekend.py AFTER a run finished (wrapped there: any failure only logs a warning and never changes the run's result).
Practice / dry / test runs are never written.  A run is written once: writing the same run_id again replaces its rows (no duplicates).
The file is replaced atomically (temp file + os.replace) so the panel never reads a half-written file.

Backfill (read-only on every source; writes only state\\results_history.csv):
    py -3 results_history.py --backfill --since 2026-10-26
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "state"
FILE_NAME = "results_history.csv"

COLUMNS = ["run_id", "date", "weekday", "kind", "chain_result", "step", "step_label", "step_status", "started", "finished", "bot_minutes",
           "rows_exported", "rejected", "worked", "remaining", "paid_count", "paid_amount", "declined", "declined_amount", "skipped", "duplicate",
           "errors", "escalation", "already_attempted", "already_paid", "insufficient", "expired", "dialer_rows", "carry_over_left_out", "note",
           "source_csv", "source_sha256", "written_at", "writer_version"]

# step key (= the chain's step id without "_wait") -> label, the counter that means "money taken", and the COMPLETE-csv statuses for $
STEPS = {
    "privatecompany2_collection": {"label": "PrivateCompany2 Collection", "paid": "Captured", "paid_status": ("success",), "money": True},
    "auth_inhouse_cron": {"label": "Auth Inhouse", "paid": "Processed", "paid_status": ("processed",), "money": True},
    "auth_cron": {"label": "Auth Cron", "paid": "Processed", "paid_status": ("processed",), "money": True},
    "privatecompany2_mailin": {"label": "E2 Mail-In", "paid": "Applied", "paid_status": ("success",), "money": False},
    }
MONEY_STEPS = tuple(k for k, v in STEPS.items() if v["money"])
LIVE_KINDS = ("chain", "weekend")


def is_live(st: dict) -> bool:
    flags = st.get("flags") or {}
    kind = str(st.get("kind") or "")
    return kind in LIVE_KINDS and not flags.get("dry_run")


def _dt(s):
    try:
        return datetime.fromisoformat(str(s)) if s else None
    except ValueError:
        return None


def _int(v):
    try:
        return int(v) if v not in (None, "") else ""
    except (TypeError, ValueError):
        return ""


def _money(v) -> float | None:
    try:
        return float(str(v).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def sum_complete_csv(path) -> dict:
    """{status: (count, amount)} of a bot's COMPLETE csv - only the 'status' and 'amount' columns are read (never card / account data)."""
    out: dict = {}
    p = Path(str(path or ""))
    if not str(path or "") or not p.is_file():
        return out
    with p.open(newline="", encoding="utf-8-sig", errors="replace") as fh:
        for row in csv.DictReader(fh):
            s = str(row.get("status") or "").strip().lower()
            a = _money(row.get("amount")) or 0.0
            n, t = out.get(s, (0, 0.0))
            out[s] = (n + 1, t + a)
    return out


def _sha(path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def _short(s, n=160) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def rows_for_run(st: dict, now: datetime | None = None) -> list[dict]:
    """The history rows of ONE finished run (status dict as chain.py / weekend.py keep it). [] for practice runs."""
    if not isinstance(st, dict) or not st.get("run_id") or not is_live(st):
        return []
    started = _dt(st.get("started"))
    if started is None:
        return []
    now = now or datetime.now()
    run_id, kind, result = str(st["run_id"]), str(st.get("kind") or ""), str(st.get("result") or "")
    base = {"run_id": run_id, "date": started.date().isoformat(), "weekday": f"{started:%a}", "kind": kind, "chain_result": result,
            "written_at": now.isoformat(timespec="seconds"), "writer_version": VERSION}
    out = [dict(base, step="chain", step_label="PC2 Cron Chain", step_status=result, started=st.get("started") or "", finished=st.get("finished") or "",
                note=_short(st.get("error")))]
    steps = {s.get("id"): s for s in st.get("steps") or [] if isinstance(s, dict)}
    for key, spec in STEPS.items():
        wait, export = steps.get(f"{key}_wait"), steps.get(f"{key}_export")
        endstep = st.get("e2" if key == "privatecompany2_mailin" else "") or {}
        if not wait and not export and not (endstep and endstep.get("enabled")):
            continue
        r = dict(base, step=key, step_label=spec["label"])
        res = (wait or {}).get("result") or {}
        cnt = res.get("counters") if isinstance(res, dict) else None
        cnt = cnt if isinstance(cnt, dict) else {}
        r["step_status"] = (wait or {}).get("status") or (str(endstep.get("result") or "").lower() if endstep else "") or "not_reached"
        if endstep and str(endstep.get("result") or "").upper() == "FAIL":
            r["step_status"] = "fail"
        r["started"], r["finished"] = (wait or {}).get("started") or "", (wait or {}).get("finished") or ""
        a, b = _dt(r["started"]), _dt(r["finished"])
        r["bot_minutes"] = round((b - a).total_seconds() / 60.0, 1) if a and b and (wait or {}).get("status") == "pass" else ""
        if export:
            r["rows_exported"], r["rejected"] = _int(export.get("rows")), _int(export.get("rejected"))
        r["worked"], r["remaining"] = _int(cnt.get("Attempted")), _int(cnt.get("Remaining"))
        if spec["paid"]:
            r["paid_count"] = _int(cnt.get(spec["paid"]))
        r["declined"], r["skipped"], r["duplicate"] = _int(cnt.get("Declined")), _int(cnt.get("Skipped")), _int(cnt.get("Duplicate"))
        r["errors"], r["escalation"] = _int(cnt.get("Errors")), _int(cnt.get("Escalation"))
        r["already_attempted"] = _int(cnt.get("Already Attempted") if "Already Attempted" in cnt else cnt.get("Already Applied"))
        r["already_paid"], r["insufficient"], r["expired"] = _int(cnt.get("Already Paid")), _int(cnt.get("Insufficient")), _int(cnt.get("Expired"))
        csv_path = (wait or {}).get("complete_csv") or (res.get("output_path") if isinstance(res, dict) and str(res.get("output_path") or "").upper().find("_COMPLETE_") >= 0 else "")
        if csv_path and spec["paid_status"]:
            sums = sum_complete_csv(csv_path)
            if sums:
                r["paid_amount"] = round(sum(sums.get(s, (0, 0.0))[1] for s in spec["paid_status"]), 2)
                r["declined_amount"] = round(sums.get("declined", (0, 0.0))[1], 2)
                r["source_csv"], r["source_sha256"] = str(csv_path), _sha(csv_path)
        if key == "privatecompany2_mailin" and endstep:
            if endstep.get("posted") is not None:
                r["paid_count"] = _int(endstep.get("posted"))
            if r.get("paid_amount") in (None, "") and endstep.get("posted_total") is not None:
                r["paid_amount"] = round(float(endstep["posted_total"]), 2)
            r["note"] = _short(endstep.get("detail"))
        out.append(r)
    return out


def no_run_row(day: date, reason: str, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    return {"run_id": f"norun_{day:%Y%m%d}", "date": day.isoformat(), "weekday": f"{day:%a}", "kind": "none", "chain_result": "NO RUN", "step": "chain",
            "step_label": "PC2 Cron Chain", "step_status": "NO RUN", "note": _short(reason), "written_at": now.isoformat(timespec="seconds"), "writer_version": VERSION}


def read_rows(path) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    try:
        with p.open(newline="", encoding="utf-8-sig") as fh:
            return [dict(r) for r in csv.DictReader(fh)]
    except (OSError, csv.Error, UnicodeDecodeError):
        return []


def write_rows(path, new_rows: list[dict]) -> int:
    """Merge `new_rows` into the file: every run_id in new_rows replaces that run's old rows (re-writing a run never duplicates it).
    A NO RUN marker for a day is dropped once a real run exists for that day.  Atomic replace."""
    if not new_rows:
        return 0
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ids = {r["run_id"] for r in new_rows}
    keep = [r for r in read_rows(p) if r.get("run_id") not in ids]
    allr = keep + [{c: r.get(c, "") for c in COLUMNS} for r in new_rows]
    real_days = {r["date"] for r in allr if r.get("kind") != "none"}
    allr = [r for r in allr if not (r.get("kind") == "none" and r.get("date") in real_days)]
    allr.sort(key=lambda r: (r.get("date") or "", r.get("run_id") or "", list(STEPS).index(r["step"]) + 1 if r.get("step") in STEPS else 0))
    tmp = p.with_name(f".{p.name}.tmp{os.getpid()}")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in allr:
            w.writerow({c: r.get(c, "") for c in COLUMNS})
    os.replace(tmp, p)
    return len(new_rows)


def append_run(st: dict, state_dir=None) -> int:
    """Called by chain.py / weekend.py when a run finished.  Returns how many rows were written (0 = practice run / nothing to write)."""
    rows = rows_for_run(st)
    return write_rows(Path(state_dir or STATE_DIR) / FILE_NAME, rows) if rows else 0


# ----------------------------------------------------------------------------- backfill (read-only on the sources)
_RE_RUN = re.compile(r"(?:chain|weekend)_report_(\d{8})_(\d{6})\.json$")


def backfill(state_dir=None, since: date | None = None, today: date | None = None) -> dict:
    sd = Path(state_dir or STATE_DIR)
    today = today or date.today()
    rows, runs, seen_days = [], [], set()
    for f in sorted(list(sd.glob("chain_report_*.json")) + list(sd.glob("weekend_report_*.json"))):
        m = _RE_RUN.search(f.name)
        if not m:
            continue
        d = datetime.strptime(m.group(1), "%Y%m%d").date()
        if since and d < since:
            continue
        try:
            st = (json.loads(f.read_text(encoding="utf-8")) or {}).get("status") or {}
        except (OSError, ValueError):
            continue
        rr = rows_for_run(st)
        if rr:
            rows += rr
            runs.append(st["run_id"])
            seen_days.add(d)
    if since:                                   # a day in the range with no live run at all -> one NO RUN marker (reason from the overnight report if any)
        d = since
        while d <= today:
            if d not in seen_days:
                reason = "no chain run that day"
                rep = sd / f"overnight_report_{d.isoformat()}.json"
                try:
                    for sec in (json.loads(rep.read_text(encoding="utf-8")) or {}).get("sections") or []:
                        if sec.get("name") == "PC2 Cron Chain":
                            reason = f"{sec.get('status')}: {sec.get('detail')}"
                except (OSError, ValueError):
                    pass
                if d < today:
                    rows.append(no_run_row(d, reason))
            d = date.fromordinal(d.toordinal() + 1)
    n = write_rows(sd / FILE_NAME, rows)
    return {"runs": runs, "rows": n, "file": str(sd / FILE_NAME)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backfill", action="store_true", help="rebuild rows from state\\chain_report_*.json + each run's COMPLETE csv")
    ap.add_argument("--since", default="", help="YYYY-MM-DD: first day to backfill")
    ap.add_argument("--state-dir", default="", help="state folder (default: this folder's state\\)")
    a = ap.parse_args(argv)
    if not a.backfill:
        ap.print_help()
        return 0
    since = datetime.strptime(a.since, "%Y-%m-%d").date() if a.since else None
    res = backfill(a.state_dir or None, since)
    print(f"backfill: {len(res['runs'])} run(s) {', '.join(res['runs'])}; {res['rows']} row(s) written -> {res['file']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
