"""Day results for the PC2 Cron Chain Results tab.

Each bot writes one JSON file at the end of its own run:
    PC2 Cron Chain\\results\\<bot>\\<YYYY-MM-DD>.json

A failed write is logged and swallowed. It must never fail the bot run.
The panel only reads this folder. chain.py is not involved.
"""
from __future__ import annotations

import csv
import json
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path

CHAIN = Path(__file__).resolve().parent
RESULTS = CHAIN / "results"
DESKTOP = CHAIN.parent
SDIR = DESKTOP / "S.D.I.R"
RDIR = DESKTOP / "R.D.I.R" / "_engine"
CK_BOT = (DESKTOP / "New UI for Bot Test" / "bots" / "Remove Processed Payments Bot")
SMTP_CONFIG = CK_BOT / "config.ini"
OWNER = "owner@example.com"
VERSION = 1

SDIR_CODES = (
    ("product", "Incorrect product", "Product wrong"),
    ("mileage", "Mileage ends in 000", "Mileage ends in zeroes"),
    ("first_pmt", "First payment date", "First pmt 2+ days off"),
    ("recording", "Missing recap", "Missing recording"),
    ("email", "Invalid email", "Invalid email"),
    ("address", "Invalid address", "Address wrong"),
    ("pricing", "Invalid price", "Invalid price"),
)
RDIR_CODES = ("G1", "G2", "G2A", "G3", "G4", "G5", "AC")
RDIR_NAMES = {
    "G1": "1 · Canceled in PrivateCompany1, open in PrivateCompany2",
    "G2": "2 · Active in PrivateCompany1, canceled in PrivateCompany2",
    "G2A": "2b · PrivateCompany2 auto-cancel, nobody acted",
    "G3": "3 · Not brought back in-house",
    "G4": "4 · Cancel requested in PrivateCompany2",
    "G5": "5 · Loan not mapped",
    "AC": "Cleanup · dead auto-canceled loan",
}
RDIR_BUCKET = {"G1": "status", "G2": "status", "G2A": "status", "G4": "status", "G3": "inhouse", "G5": "mapping"}


def _log(msg: str) -> None:
    try:
        print(f"results: {msg}")
    except Exception:
        pass


def save_day_result(bot: str, day: str, payload: dict) -> None:
    """Write results/<bot>/<day>.json. Any error is swallowed."""
    try:
        day = str(day)[:10]
        path = RESULTS / bot / f"{day}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(payload, indent=1)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(path)
    except Exception as ex:
        _log(f"results file not saved ({type(ex).__name__}: {ex}); run continues")


def load_bot(bot: str) -> list[dict]:
    """Every readable day file for one bot, oldest first. A bad file is skipped."""
    folder = RESULTS / bot
    out = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json")):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception as ex:
            _log(f"skipped {path.name} ({type(ex).__name__})")
    return out


def folder_signature() -> tuple:
    """mtime+size of every results JSON, so the panel redraws only when a file changed."""
    sig = []
    if not RESULTS.is_dir():
        return tuple()
    for path in sorted(RESULTS.glob("*/*.json")):
        try:
            st = path.stat()
            sig.append((str(path), st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    return tuple(sig)


def _blank_sdir(day: str, span: str) -> dict:
    totals = {code: 0 for code, _n, _l in SDIR_CODES}
    totals["sales"] = 0
    totals["with_issue"] = 0
    d = datetime.strptime(day, "%Y-%m-%d")
    return {
        "bot": "sdir", "date": day, "version": VERSION,
        "headline": {"label": "Sales with an issue", "value": 0},
        "totals": totals, "by_group": {}, "by_agent": {}, "ids": {c: [] for c, _n, _l in SDIR_CODES},
        "extra": {"weekend": d.weekday() >= 5, "span": span, "pct": 0},
    }


def _ck():
    src = CK_BOT / "source"
    for folder in (CK_BOT, src):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    import analysis_findings as af
    return af


def sdir_payload_from_csvs(day: str, csv_paths: list[Path], sales_log: Path | None, span: str | None = None) -> dict:
    rows = []
    for path in csv_paths:
        with path.open(encoding="utf-8-sig", newline="") as fh:
            rows.extend(list(csv.DictReader(fh)))
    af = _ck()
    findings = af.collect_findings(rows, sales_log=sales_log if sales_log and sales_log.exists() else None)
    counts = findings.get("issue_counts") or {}
    sales = int(findings.get("scanned") or 0)
    with_issue = sum(1 for r in findings.get("scan_rows") or [] if r.get("has_issue"))
    totals = {code: int(counts.get(label) or 0) for code, _name, label in SDIR_CODES}
    totals["sales"] = sales
    totals["with_issue"] = with_issue
    pct = round(100 * with_issue / sales) if sales else 0
    label_for = {label: code for code, _n, label in SDIR_CODES}
    ids = {code: [] for code, _n, _l in SDIR_CODES}
    by_agent: dict[str, dict] = {}
    by_group: dict[str, dict] = {}
    for team, stats in (findings.get("team_stats") or {}).items():
        g = {"sales": int(stats.get("sales") or 0), "with_issue": int(stats.get("issues") or 0)}
        for code, _n, label in SDIR_CODES:
            key = {"product": "product_wrong", "mileage": "mileage_zeroes", "first_pmt": "first_pmt_off",
                   "recording": "missing_recording", "email": "invalid_email", "address": "address_wrong",
                   "pricing": "pricing"}.get(code, code)
            g[code] = int(stats.get(key) or 0)
        by_group[team or "(unmatched)"] = g
        for agent, ast in (stats.get("agents") or {}).items():
            rec = by_agent.setdefault(str(agent), {"team": team or "(unmatched)", "sales": 0, "with_issue": 0,
                                                    **{c: 0 for c, _n, _l in SDIR_CODES}})
            rec["sales"] += int(ast.get("sales") or 0)
            rec["with_issue"] += int(ast.get("issues") or 0)
            for code, _n, label in SDIR_CODES:
                key = {"product": "product_wrong", "mileage": "mileage_zeroes", "first_pmt": "first_pmt_off",
                       "recording": "missing_recording", "email": "invalid_email", "address": "address_wrong",
                       "pricing": "pricing"}.get(code, code)
                rec[code] += int(ast.get(key) or 0)
    for row in findings.get("problem_rows") or []:
        qid = str(row.get("quote") or "")
        team = row.get("team") or "(unmatched)"
        agent = str(row.get("agent_code") or "")
        for label in row.get("labels") or []:
            code = label_for.get(label)
            if code and qid and qid not in ids[code]:
                ids[code].append(qid)
            if code == "pricing":
                by_group.setdefault(team, {"sales": 0, "with_issue": 0, **{c: 0 for c, _n, _l in SDIR_CODES}})
                by_group[team]["pricing"] = int(by_group[team].get("pricing") or 0) + 1
                if agent:
                    rec = by_agent.setdefault(agent, {"team": team, "sales": 0, "with_issue": 0,
                                                      **{c: 0 for c, _n, _l in SDIR_CODES}})
                    rec["pricing"] = int(rec.get("pricing") or 0) + 1
    d = datetime.strptime(day, "%Y-%m-%d")
    return {
        "bot": "sdir", "date": day, "version": VERSION,
        "headline": {"label": "Sales with an issue", "value": pct},
        "totals": totals, "by_group": by_group, "by_agent": by_agent, "ids": ids,
        "extra": {"weekend": d.weekday() >= 5 or "+" in (span or ""), "span": span or day, "pct": pct,
                  "with_issue": with_issue, "sales": sales},
    }


def sdir_payload_from_run(day: str, runs_dir: str | None, sales_log: str | None) -> dict:
    first = str(day).split("+")[0][:10]
    if not runs_dir:
        return _blank_sdir(first, str(day))
    folder = Path(runs_dir)
    csvs = sorted(folder.glob("worker_*_results.csv"))
    if not csvs:
        return _blank_sdir(first, str(day))
    log = Path(sales_log) if sales_log else None
    return sdir_payload_from_csvs(first, csvs, log, span=str(day))


def _rdir_mods():
    if str(RDIR) not in sys.path:
        sys.path.insert(0, str(RDIR))
    import rdir_report as rr
    return rr


def rdir_payload_from_csv(day: str, findings_csv: Path, new_autocancels: int | None = None) -> dict:
    rr = _rdir_mods()
    rows = list(csv.DictReader(findings_csv.open(encoding="utf-8-sig")))
    departments: dict[str, str] = {}
    try:
        import rdir_daily
        departments = rdir_daily.departments()
    except Exception as ex:
        _log(f"PrivateCompany7 groups unavailable ({type(ex).__name__}); using the agent name")
    meta = {}
    mp = findings_csv.with_suffix(".meta.json")
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    summary = rr.summarize(rows, departments, int(meta.get("loans_checked") or 0))
    totals = {code: int(summary["item_counts"].get(code) or 0) for code in RDIR_CODES}
    ids = {code: [] for code in RDIR_CODES}
    by_agent: dict[str, dict] = {}
    for row in rows:
        code = row.get("check_code") or ""
        if code not in ids:
            continue
        ident = (row.get("loan") or row.get("quoteid") or "").strip()
        if ident and ident not in ids[code]:
            ids[code].append(ident)
        agent = (row.get("agent") or "").strip() or "Autonomous"
        rec = by_agent.setdefault(agent, {c: 0 for c in RDIR_CODES})
        rec[code] += 1
    by_group = {}
    for team, counts in (summary.get("team_items") or {}).items():
        bucket = {"gaps": 0, "status": 0, "inhouse": 0, "mapping": 0}
        for code, n in counts.items():
            if code == "AC":
                continue
            bucket["gaps"] += int(n)
            bucket[RDIR_BUCKET.get(code, "status")] = bucket.get(RDIR_BUCKET.get(code, "status"), 0) + int(n)
        by_group[team] = bucket
    open_accounts = int(summary.get("accounts") or 0)
    if new_autocancels is None:
        new_autocancels = _new_autocancels(day, meta)
    return {
        "bot": "rdir", "date": day, "version": VERSION,
        "headline": {"label": "Store 3 accounts open", "value": open_accounts},
        "totals": totals, "by_group": by_group, "by_agent": by_agent, "ids": ids,
        "extra": {"new_autocancels": new_autocancels, "loans_checked": summary.get("loans_checked"),
                  "rule_note": "rule narrowed 11/04" if day >= "2026-11-04" else ""},
    }


def _resolve_meta_path(raw: str) -> Path | None:
    p = Path(raw)
    if p.is_absolute() and p.exists():
        return p
    for base in (RDIR, RDIR.parent, DESKTOP):
        cand = (base / p).resolve()
        if cand.exists():
            return cand
    return None


def _new_autocancels(day: str, meta: dict) -> int | None:
    bob = _resolve_meta_path(meta.get("bob") or "")
    msl = _resolve_meta_path(meta.get("msl") or "")
    if bob is None or msl is None:
        return None
    try:
        import pandas as pd
        import rdir_checks
        import rdir_newac
        msl_df, _posted = rdir_checks.read_msl(Path(msl))
        nac = rdir_newac.compute(bob, msl_df, pd.Timestamp(day))
        return len(nac.get("rows") or [])
    except Exception as ex:
        _log(f"new auto-cancels not counted ({type(ex).__name__})")
        return None


def publish_sdir(day: str, runs_dir: str | None = None, sales_log: str | None = None) -> None:
    try:
        save_day_result("sdir", str(day).split("+")[0][:10], sdir_payload_from_run(day, runs_dir, sales_log))
    except Exception as ex:
        _log(f"results file not saved ({type(ex).__name__}); run continues")


def publish_rdir(day: str, findings_csv: str | None, new_autocancels: int | None = None) -> None:
    try:
        if not findings_csv or not Path(findings_csv).exists():
            return
        save_day_result("rdir", day[:10], rdir_payload_from_csv(day[:10], Path(findings_csv), new_autocancels))
    except Exception as ex:
        _log(f"results file not saved ({type(ex).__name__}); run continues")


# ---------------------------------------------------------------- backfill
def backfill() -> list[str]:
    written = []
    for meta_path in sorted((SDIR / "state").glob("ck_meta_*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            target = str(meta.get("target_day") or "")
            first = target.split("+")[0][:10]
            if not first or first < "2026-10-09" or first > "2026-11-03":
                continue
            key = meta_path.stem.replace("ck_meta_", "")
            log = SDIR / "work" / key / f"MasterSaleslog_{key}.csv"
            payload = sdir_payload_from_run(target or first, meta.get("runs_dir"), str(log) if log.exists() else None)
            save_day_result("sdir", first, payload)
            written.append(f"sdir {first} sales={payload['totals'].get('sales')} pct={payload['headline']['value']}")
        except Exception as ex:
            written.append(f"sdir SKIP {meta_path.name}: {type(ex).__name__}: {ex}")
    for csv_path in sorted((RDIR / "data").glob("core_findings_*.csv")):
        day = csv_path.stem.replace("core_findings_", "")
        if len(day) == 8 and day.isdigit():
            day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        if day not in ("2026-10-30", "2026-11-03", "2026-11-04"):
            continue
        try:
            payload = rdir_payload_from_csv(day, csv_path)
            save_day_result("rdir", day, payload)
            written.append(f"rdir {day} open={payload['headline']['value']} new_ac={payload['extra'].get('new_autocancels')}")
        except Exception as ex:
            written.append(f"rdir SKIP {csv_path.name}: {type(ex).__name__}: {ex}")
    return written


# ---------------------------------------------------------------- email
def _in_range(day: str, start: str, end: str) -> bool:
    return start <= str(day)[:10] <= end


def range_dates(kind: str, today: datetime | None = None, start: str | None = None, end: str | None = None) -> tuple[str, str]:
    today = today or datetime.now()
    if kind == "custom":
        if not start or not end:
            raise ValueError("custom range needs a start and an end date")
        return start[:10], end[:10]
    days = 7 if kind == "7" else 30
    end_d = today.date()
    start_d = end_d - timedelta(days=days - 1)
    return f"{start_d:%Y-%m-%d}", f"{end_d:%Y-%m-%d}"


def _previous(start: str, end: str) -> tuple[str, str]:
    a = datetime.strptime(start, "%Y-%m-%d")
    b = datetime.strptime(end, "%Y-%m-%d")
    n = (b - a).days + 1
    prev_end = a - timedelta(days=1)
    prev_start = prev_end - timedelta(days=n - 1)
    return f"{prev_start:%Y-%m-%d}", f"{prev_end:%Y-%m-%d}"


def _slice(rows: list[dict], start: str, end: str) -> list[dict]:
    return [r for r in rows if _in_range(r.get("date") or "", start, end)]


def analysis(start: str, end: str) -> dict:
    sdir = _slice(load_bot("sdir"), start, end)
    rdir = _slice(load_bot("rdir"), start, end)
    ps, pe = _previous(start, end)
    return {
        "start": start, "end": end, "prev": (ps, pe),
        "sdir": sdir, "rdir": rdir,
        "sdir_prev": _slice(load_bot("sdir"), ps, pe),
        "rdir_prev": _slice(load_bot("rdir"), ps, pe),
    }


def _pct(part: int, whole: int) -> int:
    return round(100 * part / whole) if whole else 0


def _sum_sdir(rows: list[dict]) -> dict:
    sales = sum(int((r.get("totals") or {}).get("sales") or 0) for r in rows)
    issue = sum(int((r.get("totals") or {}).get("with_issue") or 0) for r in rows)
    codes = {c: sum(int((r.get("totals") or {}).get(c) or 0) for r in rows) for c, _n, _l in SDIR_CODES}
    return {"sales": sales, "with_issue": issue, "pct": _pct(issue, sales), **codes}


def rows_csv(data: dict) -> str:
    """One row per id stored in the JSON files for the range. No other source."""
    lines = ["bot,date,code,id,group_or_agent"]
    for bot, rows in (("sdir", data["sdir"]), ("rdir", data["rdir"])):
        for day in rows:
            ids = day.get("ids") or {}
            for code, vals in ids.items():
                for ident in vals or []:
                    lines.append(f"{bot},{day.get('date')},{code},{ident},")
    return "\n".join(lines) + "\n"


def _png_bars(days: list[dict]) -> bytes:
    from PIL import Image, ImageDraw
    codes = [c for c, _n, _l in SDIR_CODES]
    colors = {"product": (255, 107, 107), "mileage": (245, 165, 36), "first_pmt": (251, 113, 133),
              "recording": (192, 132, 252), "email": (96, 165, 250), "address": (56, 189, 248), "pricing": (163, 230, 53)}
    w, h = 920, 280
    img = Image.new("RGB", (w, h), (24, 27, 36))
    dr = ImageDraw.Draw(img)
    if not days:
        dr.text((16, 16), "No S.D.I.R days in this range", fill=(163, 169, 184))
        import io
        buf = io.BytesIO(); img.save(buf, "PNG"); return buf.getvalue()
    top, left, bottom = 20, 36, 248
    peak = 1
    for d in days:
        t = d.get("totals") or {}
        sales = int(t.get("sales") or 0) or 1
        peak = max(peak, sum(int(t.get(c) or 0) for c in codes) * 100 / sales)
    n = len(days)
    gap = (w - left - 10) / n
    bw = max(4, gap * 0.7)
    for i, d in enumerate(days):
        t = d.get("totals") or {}
        sales = int(t.get("sales") or 0) or 1
        x = left + i * gap
        y = bottom
        for code in codes:
            per = int(t.get(code) or 0) * 100 / sales
            bh = (bottom - top) * per / max(peak, 150)
            dr.rectangle([x, y - bh, x + bw, y], fill=colors[code])
            y -= bh
        if i % max(1, n // 8) == 0:
            dr.text((x, bottom + 4), str(d.get("date") or "")[5:], fill=(142, 149, 167))
    import io
    buf = io.BytesIO(); img.save(buf, "PNG"); return buf.getvalue()


def _png_lines(days: list[dict]) -> bytes:
    from PIL import Image, ImageDraw
    import io
    colors = {"G1": (52, 211, 153), "G2": (34, 197, 94), "G2A": (134, 239, 172),
              "G4": (74, 222, 128), "G3": (245, 158, 11), "G5": (163, 230, 53)}
    w, h = 640, 240
    img = Image.new("RGB", (w, h), (24, 27, 36))
    dr = ImageDraw.Draw(img)
    if not days:
        dr.text((16, 16), "No R.D.I.R days in this range", fill=(163, 169, 184))
        buf = io.BytesIO(); img.save(buf, "PNG"); return buf.getvalue()
    peak = 1
    for d in days:
        for code in colors:
            peak = max(peak, int((d.get("totals") or {}).get(code) or 0))
    left, right, top, bottom = 36, w - 20, 16, 210
    n = max(1, len(days) - 1)
    for code, color in colors.items():
        pts = []
        for i, d in enumerate(days):
            val = int((d.get("totals") or {}).get(code) or 0)
            x = left + (right - left) * (i / n)
            y = bottom - (bottom - top) * val / peak
            pts.append((x, y))
        if len(pts) >= 2:
            dr.line(pts, fill=color, width=2)
        elif pts:
            dr.ellipse([pts[0][0] - 2, pts[0][1] - 2, pts[0][0] + 2, pts[0][1] + 2], fill=color)
    buf = io.BytesIO(); img.save(buf, "PNG"); return buf.getvalue()


def _arrow(now: float, prev: float, lower_is_better: bool = True) -> str:
    delta = now - prev
    if abs(delta) < 0.5:
        return "flat"
    good = (delta < 0) if lower_is_better else (delta > 0)
    sign = "down" if delta < 0 else "up"
    word = "better" if good else "worse"
    return f"{sign} {abs(delta):.1f} ({word})"


def build_html(data: dict) -> tuple[str, list[tuple[str, bytes]]]:
    """2026-11-04: the email now matches the approved mockup (results_email.py). The plain builder below is only a fallback."""
    try:
        if str(CHAIN) not in sys.path:
            sys.path.insert(0, str(CHAIN))
        import results_email
        return results_email.build(data)
    except Exception:
        _log("results_email failed, used the plain layout: " + traceback.format_exc(limit=3))
        return _build_html_plain(data)


def _build_html_plain(data: dict) -> tuple[str, list[tuple[str, bytes]]]:
    cur, prev = _sum_sdir(data["sdir"]), _sum_sdir(data["sdir_prev"])
    rdir, rprev = data["rdir"], data["rdir_prev"]
    open_now = int((rdir[-1].get("headline") or {}).get("value") or 0) if rdir else 0
    open_prev = int((rprev[-1].get("headline") or {}).get("value") or 0) if rprev else 0
    images = [("sdir_bars", _png_bars([d for d in data["sdir"] if not (d.get("extra") or {}).get("weekend")])),
              ("rdir_lines", _png_lines(rdir))]
    rows = []
    for code, name, _label in SDIR_CODES:
        a = _per100(cur, code)
        b = _per100(prev, code)
        rows.append(f"<tr><td>{name}</td><td align='right'>{b}</td><td align='right'>{a}</td><td>{_arrow(a, b)}</td></tr>")
    agents = _repeat_agents(data["sdir"])
    agent_rows = "".join(
        f"<tr><td>{a['code']}</td><td>{a['team']}</td><td align='right'>{a['days']}</td><td align='right'>{a['findings']}</td></tr>"
        for a in agents[:8]) or "<tr><td colspan='4'>No repeat agents in this range.</td></tr>"
    groups = _top_groups(rdir[-1] if rdir else None)
    group_rows = "".join(
        f"<tr><td>{name}</td><td align='right'>{g['gaps']}</td><td align='right'>{g['status']}</td>"
        f"<td align='right'>{g['inhouse']}</td><td align='right'>{g['mapping']}</td></tr>"
        for name, g in groups) or "<tr><td colspan='5'>No R.D.I.R day in this range.</td></tr>"
    fix = _fix_rate(rprev, rdir)
    html = f"""<!DOCTYPE html><html><body style="margin:0;background:#f4f5f7;font-family:Segoe UI,Arial,sans-serif;color:#111;">
<div style="max-width:720px;margin:0 auto;padding:16px;">
<div style="background:#14532d;color:#fff;padding:16px 18px;">
<div style="font-size:12px;letter-spacing:.08em;">PC2 RESULTS</div>
<div style="font-size:20px;font-weight:700;">{data['start']} to {data['end']}</div>
<div style="font-size:12px;opacity:.85;">Compared with {data['prev'][0]} to {data['prev'][1]}. Sent only when someone presses Send report.</div>
</div>
<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:12px;"><tr>
<td width="25%" style="background:#fff;border:1px solid #e5e7eb;padding:12px;"><div style="font-size:11px;color:#6b7280;">S.D.I.R ISSUE RATE</div><div style="font-size:26px;font-weight:700;">{cur['pct']}%</div><div style="font-size:12px;">{cur['with_issue']} of {cur['sales']} · {_arrow(cur['pct'], prev['pct'])}</div></td>
<td width="8"></td>
<td width="25%" style="background:#fff;border:1px solid #e5e7eb;padding:12px;"><div style="font-size:11px;color:#6b7280;">R.D.I.R OPEN</div><div style="font-size:26px;font-weight:700;">{open_now}</div><div style="font-size:12px;">{_arrow(open_now, open_prev)}</div></td>
<td width="8"></td>
<td width="25%" style="background:#fff;border:1px solid #e5e7eb;padding:12px;"><div style="font-size:11px;color:#6b7280;">FIX RATE</div><div style="font-size:26px;font-weight:700;">{fix}</div><div style="font-size:12px;">fixed vs the previous R.D.I.R day</div></td>
<td width="8"></td>
<td width="25%" style="background:#fff;border:1px solid #e5e7eb;padding:12px;"><div style="font-size:11px;color:#6b7280;">NEW AUTO-CANCELS</div><div style="font-size:26px;font-weight:700;">{_last_extra(rdir, 'new_autocancels')}</div><div style="font-size:12px;">latest day in range</div></td>
</tr></table>
<h2 style="font-size:16px;">S.D.I.R findings per 100 sales</h2>
<img src="cid:sdir_bars" width="640" style="max-width:100%;height:auto;border:1px solid #e5e7eb;">
<table width="100%" cellpadding="6" cellspacing="0" style="background:#fff;border:1px solid #e5e7eb;font-size:13px;">
<tr style="background:#f3f5f8;"><th align="left">Finding</th><th>per 100 prior</th><th>per 100 this range</th><th align="left">change</th></tr>
{''.join(rows)}
</table>
<h2 style="font-size:16px;">Repeat agents</h2>
<table width="100%" cellpadding="6" cellspacing="0" style="background:#fff;border:1px solid #e5e7eb;font-size:13px;">
<tr style="background:#f3f5f8;"><th align="left">Agent</th><th align="left">Team</th><th>Days flagged</th><th>Findings</th></tr>
{agent_rows}
</table>
<h2 style="font-size:16px;">R.D.I.R open gaps</h2>
<img src="cid:rdir_lines" width="640" style="max-width:100%;height:auto;border:1px solid #e5e7eb;">
<h2 style="font-size:16px;">PrivateCompany7 groups on the latest R.D.I.R day</h2>
<table width="100%" cellpadding="6" cellspacing="0" style="background:#fff;border:1px solid #e5e7eb;font-size:13px;">
<tr style="background:#f3f5f8;"><th align="left">Group</th><th>Gaps</th><th>Status</th><th>In-house</th><th>Mapping</th></tr>
{group_rows}
</table>
<p style="font-size:12px;color:#6b7280;">Rows for this range are attached as CSV. Charts are pictures, so Outlook does not need JavaScript.</p>
</div></body></html>"""
    return html, images


def _per100(totals: dict, code: str) -> float:
    sales = int(totals.get("sales") or 0)
    return round(int(totals.get(code) or 0) * 100 / sales, 1) if sales else 0.0


def _repeat_agents(days: list[dict]) -> list[dict]:
    weekdays = [d for d in days if not (d.get("extra") or {}).get("weekend")][-10:]
    bag: dict[str, dict] = {}
    for d in weekdays:
        for code, rec in (d.get("by_agent") or {}).items():
            findings = sum(int(rec.get(c) or 0) for c, _n, _l in SDIR_CODES)
            if findings <= 0:
                continue
            row = bag.setdefault(code, {"code": code, "team": rec.get("team") or "", "days": 0, "findings": 0})
            row["days"] += 1
            row["findings"] += findings
            row["team"] = rec.get("team") or row["team"]
    return sorted(bag.values(), key=lambda r: (-r["days"], -r["findings"]))


def _top_groups(day: dict | None) -> list[tuple[str, dict]]:
    if not day:
        return []
    items = list((day.get("by_group") or {}).items())
    items.sort(key=lambda kv: -int((kv[1] or {}).get("gaps") or 0))
    return items[:12]


def _last_extra(days: list[dict], key: str):
    if not days:
        return "—"
    val = (days[-1].get("extra") or {}).get(key)
    return "—" if val is None else val


def _fix_rate(prev_days: list[dict], cur_days: list[dict]) -> str:
    if not prev_days or not cur_days:
        return "—"
    before = prev_days[-1].get("ids") or {}
    after = cur_days[-1].get("ids") or {}
    prior = {i for code, vals in before.items() if code != "AC" for i in (vals or [])}
    if not prior:
        return "—"
    still = {i for code, vals in after.items() if code != "AC" for i in (vals or [])}
    fixed = len(prior - still)
    return f"{round(100 * fixed / len(prior))}%"


def render_report(kind: str = "7", start: str | None = None, end: str | None = None) -> tuple[str, dict, list[tuple[str, bytes]], str]:
    a, b = range_dates(kind, start=start, end=end)
    data = analysis(a, b)
    html, images = build_html(data)
    return html, data, images, rows_csv(data)


def send_report(to: list[str], kind: str = "7", start: str | None = None, end: str | None = None) -> dict:
    """Send one email through Bot_Report. Never called on a schedule."""
    from email.mime.application import MIMEApplication
    from email.mime.image import MIMEImage
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formatdate, make_msgid
    import smtplib
    from configparser import ConfigParser

    to = [t.strip().lower() for t in to if t and t.strip()]
    if not to:
        raise ValueError("no recipients")
    html, data, images, sheet = render_report(kind, start, end)
    cp = ConfigParser(interpolation=None)
    cp.read(SMTP_CONFIG, encoding="utf-8")
    e = cp["email"]
    msg = MIMEMultipart("related")
    msg["Subject"] = f"PC2 Results {data['start']} to {data['end']}"
    msg["To"] = ", ".join(to)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="example.com")
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(
        f"PC2 Results {data['start']} to {data['end']}. Charts are in the HTML part. Rows are attached.",
        "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    msg.attach(alt)
    for cid, blob in images:
        img = MIMEImage(blob, _subtype="png")
        img.add_header("Content-ID", f"<{cid}>")
        img.add_header("Content-Disposition", "inline", filename=f"{cid}.png")
        msg.attach(img)
    att = MIMEApplication(sheet.encode("utf-8"), Name=f"PC2 Results rows {data['start']} to {data['end']}.csv")
    att["Content-Disposition"] = f'attachment; filename="PC2 Results rows {data["start"]} to {data["end"]}.csv"'
    msg.attach(att)
    smtp = smtplib.SMTP(e["smtp_host"], e.getint("smtp_port"), timeout=180)
    try:
        if e.getboolean("use_tls", fallback=True):
            smtp.starttls()
        smtp.login(e["smtp_user"], e["smtp_password"])
        msg["From"] = e["from_email"]
        refused = smtp.sendmail(e["from_email"], to, msg.as_string()) or {}
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
    preview = CHAIN / "preview" / f"Results report {data['start']} to {data['end']}.html"
    preview.parent.mkdir(parents=True, exist_ok=True)
    try:
        import results_email
        preview.write_text(results_email.preview_html(html, images), encoding="utf-8")   # pictures inlined for a browser
    except Exception:
        preview.write_text(html, encoding="utf-8")
    return {"to": to, "subject": msg["Subject"], "refused": {k: str(v) for k, v in refused.items()},
            "html": str(preview), "start": data["start"], "end": data["end"]}


if __name__ == "__main__":
    for line in backfill():
        print(line)
