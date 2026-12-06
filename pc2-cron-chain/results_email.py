"""PC2 Results email (2026-11-04 rebuild to match preview\\Results tab mockup.html).

Outlook-safe: tables + inline styles + bgcolor only, charts are PNG pictures (cid: images).
build(data) -> (html, images). preview_html(html, images) -> the same page with the pictures inlined, for a browser.
Reads only the data results_lib.analysis() hands it. Sends nothing itself.
"""
from __future__ import annotations

import base64
import io
import math
from html import escape

# mockup colours
BG, SURF, BORDER, ROW, TEXT, MUTED, FAINT = "#0f1117", "#181b24", "#2e3444", "#20242f", "#eef0f5", "#a3a9b8", "#8e95a7"
GREEN, RED, AMBER, VIOLET = "#22c55e", "#ff6b6b", "#f5a524", "#c084fc"
SDIR_TYPES = (
    ("product", "Incorrect product", "#ff6b6b"),
    ("mileage", "Mileage ends in 000", "#f5a524"),
    ("first_pmt", "First payment date", "#fb7185"),
    ("recording", "Missing recap", "#c084fc"),
    ("email", "Invalid email", "#60a5fa"),
    ("address", "Invalid address", "#38bdf8"),
    ("pricing", "Invalid price", "#a3e635"),
)
RDIR_GAPS = (
    ("G1", "1", "Canceled in PrivateCompany1, open in PrivateCompany2", "#34d399"),
    ("G2", "2", "Active in PrivateCompany1, canceled in PrivateCompany2", "#22c55e"),
    ("G2A", "2b", "PrivateCompany2 auto-cancel, nobody acted", "#86efac"),
    ("G4", "4", "Cancel requested in PrivateCompany2", "#4ade80"),
    ("G3", "3", "Not brought back in-house", "#f59e0b"),
    ("G5", "5", "Loan not mapped", "#a3e635"),
)
NO_AGENT = {"", "(no code)", "none", "None"}
FONT = "font-family:'Segoe UI',Arial,sans-serif;"
SCALE = 2                       # charts are drawn at 2x and shown at 1x, so they stay sharp


# ----------------------------------------------------------------------------- numbers
def _i(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _sales(d: dict) -> int:
    return _i((d.get("totals") or {}).get("sales"))


def _pct_day(d: dict) -> int:
    t = d.get("totals") or {}
    s = _i(t.get("sales"))
    return round(100 * _i(t.get("with_issue")) / s) if s else 0


def _sum(rows: list[dict]) -> dict:
    out = {"sales": sum(_sales(r) for r in rows), "with_issue": sum(_i((r.get("totals") or {}).get("with_issue")) for r in rows)}
    for code, *_x in SDIR_TYPES:
        out[code] = sum(_i((r.get("totals") or {}).get(code)) for r in rows)
    out["pct"] = round(100 * out["with_issue"] / out["sales"]) if out["sales"] else 0
    return out


def _per100(tot: dict, code: str) -> float:
    return round(tot.get(code, 0) * 100 / tot["sales"], 1) if tot.get("sales") else 0.0


def _weekdays(rows: list[dict]) -> list[dict]:
    return [d for d in rows if not (d.get("extra") or {}).get("weekend")]


def _md(date: str) -> str:
    return f"{date[5:7]}/{date[8:10]}" if len(date or "") >= 10 else str(date or "")


def _delta(now: float, prev: float, flat: float = 0.5, digits: int = 1, unit: str = "") -> str:
    d = now - prev
    if abs(d) < flat:
        return f'<span style="color:{MUTED}">&asymp; flat</span>'
    col = GREEN if d < 0 else RED
    num = f"{abs(d):.{digits}f}" if digits else f"{abs(round(d))}"
    return f'<span style="color:{col}">{"&#9650;" if d > 0 else "&#9660;"} {num}{unit}</span>'


# ----------------------------------------------------------------------------- pictures (PIL)
def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    for name in (("seguisb.ttf", "segoeuib.ttf") if bold else ("segoeui.ttf",)):
        try:
            return ImageFont.truetype(f"C:\\Windows\\Fonts\\{name}", size * SCALE)
        except OSError:
            continue
    return ImageFont.load_default()


def _rgb(h: str):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _canvas(w: int, h: int):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w * SCALE, h * SCALE), _rgb(SURF))
    return img, ImageDraw.Draw(img)


def _nice_max(peak: float, step: int):
    if peak > step * 8:
        step *= 2
    return max(step, int(math.ceil(peak / step) * step)), step


def spark_png(values, color: str, w: int = 150, h: int = 34) -> bytes:
    img, dr = _canvas(w, h)
    vals = [float(v) for v in values if v is not None]
    if vals:
        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1.0
        n = max(1, len(vals) - 1)
        pts = [((3 + (w - 6) * (i / n if len(vals) > 1 else 1)) * SCALE,
                ((3 + (h - 6) * (1 - (v - lo) / span)) if hi != lo else h / 2) * SCALE) for i, v in enumerate(vals)]
        if len(pts) > 1:
            dr.line(pts, fill=_rgb(color), width=2 * SCALE, joint="curve")
        x, y = pts[-1]
        r = 3 * SCALE
        dr.ellipse([x - r, y - r, x + r, y + r], fill=_rgb(color))
    return _png(img)


def bars_png(days: list[dict], w: int = 680, h: int = 260) -> bytes:
    img, dr = _canvas(w, h)
    f = _font(10)
    s = SCALE
    if not days:
        dr.text((16 * s, 16 * s), "No weekday S.D.I.R results in this range.", fill=_rgb(MUTED), font=_font(12))
        return _png(img)
    left, right, top, bottom = 40, w - 10, 12, h - 24
    stacks = [sum(_i((d.get("totals") or {}).get(c)) * 100 / (_sales(d) or 1) for c, *_x in SDIR_TYPES) for d in days]
    ymax, step = _nice_max(max(stacks + [100]), 25)
    sy = (bottom - top) / ymax
    for v in range(0, ymax + 1, step):
        y = bottom - v * sy
        dr.line([(left * s, y * s), (right * s, y * s)], fill=_rgb(BORDER), width=s)
        dr.text(((left - 6) * s, y * s), str(v), fill=_rgb(FAINT), font=f, anchor="rm")
    n = len(days)
    slot = (right - left) / n
    bw = max(3.0, slot * 0.72)
    every = max(1, math.ceil(n / 12))
    line = []
    for i, d in enumerate(days):
        x = left + i * slot + (slot - bw) / 2
        y = bottom
        sales = _sales(d) or 1
        for code, _n, col in SDIR_TYPES:
            bh = _i((d.get("totals") or {}).get(code)) * 100 / sales * sy
            if bh > 0:
                dr.rectangle([x * s, (y - bh) * s, (x + bw) * s, y * s], fill=_rgb(col))
            y -= bh
        cx = x + bw / 2
        if i % every == 0 or i == n - 1:
            dr.text((cx * s, (bottom + 12) * s), _md(d.get("date")), fill=_rgb(FAINT), font=f, anchor="mm")
        line.append((cx * s, (bottom - _pct_day(d) * sy) * s))
    for a, b in zip(line, line[1:]):                    # dashed white line = % with any issue
        dist = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
        k, dash, gap = 0.0, 4 * s, 3 * s
        while k < dist:
            e = min(k + dash, dist)
            dr.line([(a[0] + (b[0] - a[0]) * k / dist, a[1] + (b[1] - a[1]) * k / dist),
                     (a[0] + (b[0] - a[0]) * e / dist, a[1] + (b[1] - a[1]) * e / dist)], fill=_rgb(TEXT), width=2 * s)
            k += dash + gap
    return _png(img)


def lines_png(days: list[dict], w: int = 680, h: int = 230) -> bytes:
    img, dr = _canvas(w, h)
    f, fb = _font(10), _font(10, True)
    s = SCALE
    if not days:
        dr.text((16 * s, 16 * s), "No R.D.I.R results in this range.", fill=_rgb(MUTED), font=_font(12))
        return _png(img)
    left, right, top, bottom = 40, w - 34, 12, h - 24
    peak = max([_i((d.get("totals") or {}).get(c)) for d in days for c, *_x in RDIR_GAPS] + [10])
    ymax, step = _nice_max(peak, 50)
    sy = (bottom - top) / ymax
    for v in range(0, ymax + 1, step):
        y = bottom - v * sy
        dr.line([(left * s, y * s), (right * s, y * s)], fill=_rgb(BORDER), width=s)
        dr.text(((left - 6) * s, y * s), str(v), fill=_rgb(FAINT), font=f, anchor="rm")
    n = len(days)
    xs = [left + 20 + (right - left - 40) * (i / (n - 1) if n > 1 else 0.5) for i in range(n)]
    every = max(1, math.ceil(n / 12))
    for i, d in enumerate(days):
        if i % every == 0 or i == n - 1:
            dr.text((xs[i] * s, (bottom + 12) * s), _md(d.get("date")), fill=_rgb(FAINT), font=f, anchor="mm")
    for code, short, _name, col in RDIR_GAPS:
        pts = [(xs[i] * s, (bottom - _i((d.get("totals") or {}).get(code)) * sy) * s) for i, d in enumerate(days)]
        if len(pts) > 1:
            dr.line(pts, fill=_rgb(col), width=2 * s, joint="curve")
        for x, y in pts:
            dr.ellipse([x - 2.5 * s, y - 2.5 * s, x + 2.5 * s, y + 2.5 * s], fill=_rgb(col))
        dr.text((pts[-1][0] + 8 * s, pts[-1][1]), short, fill=_rgb(col), font=fb, anchor="lm")
    return _png(img)


# ----------------------------------------------------------------------------- html pieces
def _img(cid: str, w: int, h: int) -> str:
    return f'<img src="cid:{cid}" width="{w}" height="{h}" alt="" style="display:block;border:0;width:{w}px;height:{h}px;">'


def _panel(inner: str, pad: str = "14px 16px") -> str:
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="{SURF}" '
            f'style="background:{SURF};border:1px solid {BORDER};border-radius:8px;"><tr><td style="padding:{pad};">{inner}</td></tr></table>')


def _h2(title: str, sub: str = "") -> str:
    out = f'<div style="{FONT}font-size:16px;font-weight:700;color:{TEXT};margin:22px 0 2px;">{escape(title)}</div>'
    if sub:
        out += f'<div style="{FONT}font-size:12px;color:{MUTED};margin:0 0 10px;">{sub}</div>'
    return out


def _section(title: str) -> str:
    return (f'<div style="{FONT}font-size:12px;color:{VIOLET};text-transform:uppercase;letter-spacing:.1em;'
            f'margin-top:28px;border-top:1px solid {BORDER};padding-top:14px;">{escape(title)}</div>')


def _table(headers, rows, numeric=()) -> str:
    th = "".join(f'<th align="{"right" if j in numeric else "left"}" style="{FONT}color:{FAINT};font-weight:600;font-size:11px;'
                 f'padding:6px 8px;border-bottom:1px solid {BORDER};">{h}</th>' for j, h in enumerate(headers))
    body = ""
    for r in rows:
        body += "<tr>" + "".join(f'<td align="{"right" if j in numeric else "left"}" style="{FONT}color:{TEXT};font-size:13px;'
                                 f'padding:6px 8px;border-bottom:1px solid {ROW};">{c}</td>' for j, c in enumerate(r)) + "</tr>"
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{th}</tr>{body}</table>'


def _dot(col: str) -> str:
    return f'<span style="display:inline-block;width:9px;height:9px;background:{col};margin-right:7px;">&nbsp;</span>'


def _legend(items) -> str:
    return "".join(f'<span style="{FONT}font-size:11px;color:{MUTED};margin-right:12px;white-space:nowrap;">'
                   f'<span style="display:inline-block;width:12px;height:{2 if line else 9}px;background:{col};margin-right:5px;'
                   f'vertical-align:middle;">&nbsp;</span>{escape(name)}</span> ' for name, col, line in items)


def _flow(carried: int, new: int, col: str) -> str:
    total = carried + new
    if not total:
        return f'<table role="presentation" width="140" cellpadding="0" cellspacing="0"><tr><td height="9" bgcolor="{ROW}" style="background:{ROW};font-size:1px;line-height:1px;">&nbsp;</td></tr></table>'
    a = round(100 * carried / total)
    cells = ""
    if a:
        cells += f'<td width="{a}%" height="9" bgcolor="{col}" style="background:{col};opacity:.55;font-size:1px;line-height:1px;">&nbsp;</td>'
    if a < 100:
        cells += f'<td width="{100 - a}%" height="9" bgcolor="{RED}" style="background:{RED};font-size:1px;line-height:1px;">&nbsp;</td>'
    return f'<table role="presentation" width="140" cellpadding="0" cellspacing="0"><tr>{cells}</tr></table>'


def _squares(flags) -> str:
    return "".join(f'<span style="color:{AMBER if on else BORDER};font-size:12px;letter-spacing:1px;">&#9632;</span>' for on in flags)


def _card(title: str, value: str, sub: str, spark_cid: str | None) -> str:
    spark = _img(spark_cid, 150, 34) if spark_cid else ""
    return (f'<td valign="top" width="33%" bgcolor="{SURF}" style="background:{SURF};border:1px solid {BORDER};border-radius:8px;padding:12px 14px;">'
            f'<div style="{FONT}color:{FAINT};font-size:11px;text-transform:uppercase;letter-spacing:.06em;">{title}</div>'
            f'<div style="{FONT}color:{TEXT};font-size:28px;font-weight:700;margin:4px 0 2px;">{value}</div>'
            f'<div style="{FONT}color:{MUTED};font-size:12px;min-height:30px;">{sub}</div>{spark}</td>')


def repeat_agents(weekdays: list[dict], n: int = 8) -> list[dict]:
    window = weekdays[-10:]
    bag: dict = {}
    for i, d in enumerate(window):
        for code, rec in (d.get("by_agent") or {}).items():
            if str(code).strip() in NO_AGENT:
                continue
            row = bag.setdefault(code, {"code": code, "team": rec.get("team") or "", "flags": [False] * len(window), "findings": 0, "sales": 0})
            f = sum(_i(rec.get(c)) for c, *_x in SDIR_TYPES)
            row["findings"] += f
            row["sales"] += _i(rec.get("sales"))
            row["flags"][i] = row["flags"][i] or f > 0
            row["team"] = rec.get("team") or row["team"]
    rows = [r for r in bag.values() if any(r["flags"])]
    rows.sort(key=lambda r: (-sum(r["flags"]), -r["findings"]))
    return rows[:n]


def _teams(rows: list[dict]) -> dict:
    out: dict = {}
    for d in rows:
        for name, g in (d.get("by_group") or {}).items():
            rec = out.setdefault(name, [0, 0])
            rec[0] += _i(g.get("sales"))
            rec[1] += sum(_i(g.get(c)) for c, *_x in SDIR_TYPES)
    return out


# ----------------------------------------------------------------------------- the email
def build(data: dict) -> tuple[str, list[tuple[str, bytes]]]:
    images: list[tuple[str, bytes]] = []
    sd, sp = _weekdays(data["sdir"]), _weekdays(data["sdir_prev"])
    rd, rp = data["rdir"], data["rdir_prev"]
    cur, prev = _sum(sd), _sum(sp)
    start, end = data["start"], data["end"]
    ps, pe = data["prev"]

    # ---- cards
    cards = []
    if sd:
        sub = f'{cur["with_issue"]:,} of {cur["sales"]:,} policies'
        if sp:
            sub += f' &middot; {_delta(cur["pct"], prev["pct"], flat=1, digits=0, unit=" pts")} vs {_md(ps)}&ndash;{_md(pe)}'
        series = [_pct_day(d) for d in (sp + sd)]
        images.append(("spark_sdir", spark_png(series, RED if len(series) > 1 and series[-1] > series[0] else GREEN)))
        cards.append(_card("S.D.I.R &middot; sales with an issue", f'{cur["pct"]}%', sub, "spark_sdir"))
    else:
        cards.append(_card("S.D.I.R &middot; sales with an issue", "&mdash;", "no S.D.I.R days in this range", None))
    all_r = rp + rd
    if rd:
        now = _i((rd[-1].get("headline") or {}).get("value"))
        base = all_r[-2] if len(all_r) > 1 else None
        sub = _md(rd[-1].get("date"))
        if base:
            sub += f' &middot; {_delta(now, _i((base.get("headline") or {}).get("value")), flat=1, digits=0)} vs {_md(base.get("date"))}'
        fr = _fix_rate(base, rd[-1])
        if fr:
            sub += f'<br>fix rate {fr}'
        series = [_i((d.get("headline") or {}).get("value")) for d in all_r]
        images.append(("spark_rdir", spark_png(series, RED if len(series) > 1 and series[-1] > series[0] else GREEN)))
        cards.append(_card("R.D.I.R &middot; Store 3 accounts open", f"{now:,}", sub, "spark_rdir"))
        ac = [(d.get("extra") or {}).get("new_autocancels") for d in rd]
        ac = [v for v in ac if v is not None]
        detail = ", ".join(f'{_md(d.get("date"))} {(d.get("extra") or {}).get("new_autocancels")}' for d in rd
                           if (d.get("extra") or {}).get("new_autocancels") is not None)
        images.append(("spark_ac", spark_png(ac, RED if ac and ac[-1] else GREEN)))
        cards.append(_card("New PrivateCompany2 auto-cancels", f"{sum(ac):,}" if ac else "&mdash;",
                           f"total in range &middot; {detail}" if detail else "none recorded", "spark_ac"))
    else:
        cards.append(_card("R.D.I.R &middot; Store 3 accounts open", "&mdash;", "no R.D.I.R days in this range", None))
    gapcell = '<td width="12" style="font-size:1px;">&nbsp;</td>'
    card_row = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{gapcell.join(cards)}</tr></table>')

    # ---- S.D.I.R
    images.append(("sdir_bars", bars_png(sd)))
    legend = _legend([(n, c, False) for _k, n, c in SDIR_TYPES] + [("% of sales with any issue (0-100)", TEXT, True)])
    better = []
    for k, (code, name, col) in enumerate(SDIR_TYPES):
        a, b = _per100(prev, code), _per100(cur, code)
        series = [_i((d.get("totals") or {}).get(code)) * 100 / (_sales(d) or 1) for d in (sp + sd)]
        cid = f"spark_t{k}"
        images.append((cid, spark_png(series, GREEN if b < a else RED, w=110, h=24)))
        better.append([_dot(col) + escape(name), f"{a:.1f}" if sp else "&mdash;", f"{b:.1f}",
                       _delta(b, a) if sp else f'<span style="color:{MUTED}">no earlier days</span>', _img(cid, 110, 24)])
    tnow, told = _teams(sd), _teams(sp)
    teams = []
    for name, (s, f) in sorted(tnow.items(), key=lambda kv: -kv[1][0])[:8]:
        r_now = round(f * 100 / s) if s else 0
        pss, pf = told.get(name, (0, 0))
        r_old = round(pf * 100 / pss) if pss else None
        teams.append([escape(name), f"{s:,}", "&mdash;" if r_old is None else str(r_old), str(r_now),
                      _delta(r_now, r_old, flat=1, digits=0) if r_old is not None else f'<span style="color:{MUTED}">new</span>'])
    agents = [[escape(str(r["code"])), escape(r["team"] or "-"), _squares(r["flags"]) + f'&nbsp; {sum(r["flags"])}/{len(r["flags"])}',
               str(r["findings"]), str(r["sales"]), f'{(r["findings"] / r["sales"]) if r["sales"] else 0:.1f}']
              for r in repeat_agents(sp + sd)]

    # ---- R.D.I.R
    rdir_html = ""
    if rd:
        images.append(("rdir_lines", lines_png(all_r[-30:])))
        last = rd[-1]
        base = all_r[-2] if len(all_r) > 1 else None
        before, after = (base or {}).get("ids") or {}, last.get("ids") or {}
        note = (last.get("extra") or {}).get("rule_note") or ""
        grows = []
        for code, short, name, col in RDIR_GAPS:
            now_ids, old_ids = set(after.get(code) or []), set(before.get(code) or [])
            new, carried, fixed = len(now_ids - old_ids), len(now_ids & old_ids), len(old_ids - now_ids)
            tag = (f' <span style="font-size:10px;color:{AMBER};border:1px solid {AMBER};padding:0 5px;">{escape(note)}</span>'
                   if code == "G3" and note else "")
            grows.append([_dot(col) + f"{short} &middot; {escape(name)}{tag}", str(_i((last.get("totals") or {}).get(code))),
                          f'<span style="color:{RED if new else MUTED}">{new}</span>', str(carried),
                          f'<span style="color:{GREEN if fixed else MUTED}">{fixed}</span>', _flow(carried, new, col)])
        groups = sorted((last.get("by_group") or {}).items(), key=lambda kv: -_i((kv[1] or {}).get("gaps")))[:12]
        yrows = [[escape(n), str(_i(g.get("gaps"))), str(_i(g.get("status"))), str(_i(g.get("inhouse"))), str(_i(g.get("mapping")))]
                 for n, g in groups]
        cmp_sub = (f"{_md(base.get('date'))} &rarr; {_md(last.get('date'))}, by account. Fix rate = fixed &divide; the earlier day's open."
                   if base else "Only one R.D.I.R day so far, so nothing to compare yet.")
        rdir_html = (
            _section("R.D.I.R \u00b7 Store 3 PrivateCompany1 vs PrivateCompany2")
            + _h2("Open gaps per day", f"{len(all_r[-30:])} R.D.I.R day(s) shown.")
            + _panel(_img("rdir_lines", 680, 230) + '<div style="margin-top:6px;">'
                     + _legend([(f"{s} \u00b7 {n}", c, False) for _k, s, n, c in RDIR_GAPS]) + "</div>")
            + _h2("New, carried over, fixed", cmp_sub)
            + _panel(_table(["Gap", f"open<br>{_md(last.get('date'))}", "new", "carried<br>over", "fixed", ""], grows, numeric=(1, 2, 3, 4)))
            + _h2(f"By PrivateCompany7 group \u00b7 {_md(last.get('date'))}", "Who the open gaps belong to.")
            + _panel(_table(["PrivateCompany7 group", "gaps", "status", "in-house", "mapping"], yrows, numeric=(1, 2, 3, 4))))
    else:
        rdir_html = _section("R.D.I.R \u00b7 Store 3 PrivateCompany1 vs PrivateCompany2") + f'<div style="{FONT}color:{MUTED};font-size:13px;margin-top:10px;">No R.D.I.R days in this range.</div>'

    sdir_html = (
        _section("S.D.I.R \u00b7 Sales Data Integrity")
        + _h2("Findings per 100 sales, by type",
              "Each bar = one weekday's sales (per 100, so busy and slow days compare). Dashed line = % of sales with any issue.")
        + _panel(_img("sdir_bars", 680, 260) + f'<div style="margin-top:6px;">{legend}</div>')
        + _h2("Is it getting better?", f"This range vs {_md(ps)}&ndash;{_md(pe)}. Green &#9660; = fewer.")
        + _panel(_table(["Finding", "per 100 sales<br>before", "this range", "change", "trend"], better, numeric=(1, 2, 3)))
        + _h2("Teams", "Findings per 100 sales by sales-log team.")
        + _panel(_table(["Team (sales log)", "sales", "per 100<br>before", "this range", "change"], teams, numeric=(1, 2, 3, 4))
                 if teams else f'<span style="color:{MUTED}">No team data in this range.</span>')
        + _h2("Repeat agents", "Agent codes with findings on the most of the last 10 weekdays (coaching list).")
        + _panel(_table(["Agent code", "Team", "Days flagged (last 10 weekdays)", "findings", "sales", "per sale"], agents,
                        numeric=(3, 4, 5)) if agents else f'<span style="color:{MUTED}">No repeat agents.</span>'))

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark">
<title>PC2 Results {start} to {end}</title></head>
<body style="margin:0;padding:0;background:{BG};" bgcolor="{BG}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="{BG}" style="background:{BG};"><tr><td align="center" style="padding:18px 12px;">
<table role="presentation" width="720" cellpadding="0" cellspacing="0" style="width:720px;max-width:720px;"><tr><td style="{FONT}color:{TEXT};font-size:13px;">
<div style="{FONT}font-size:12px;color:{VIOLET};text-transform:uppercase;letter-spacing:.1em;">PC2 Cron Chain &middot; Results</div>
<div style="{FONT}font-size:22px;font-weight:700;color:{TEXT};margin:4px 0 2px;">{_md(start)} &ndash; {_md(end)}, {end[:4]}</div>
<div style="{FONT}font-size:12px;color:{MUTED};margin-bottom:16px;">Compared with {_md(ps)} &ndash; {_md(pe)}. Sent only when someone presses Send report.</div>
{card_row}
{sdir_html}
{rdir_html}
<div style="{FONT}font-size:11px;color:{FAINT};margin-top:24px;border-top:1px solid {BORDER};padding-top:10px;">
The rows for this range are attached as a CSV file. Charts are pictures, so Outlook shows them as-is.</div>
</td></tr></table></td></tr></table></body></html>"""
    return html, images


def _fix_rate(base: dict | None, last: dict) -> str:
    if not base:
        return ""
    before = {i for c, v in (base.get("ids") or {}).items() if c != "AC" for i in (v or [])}
    after = {i for c, v in (last.get("ids") or {}).items() if c != "AC" for i in (v or [])}
    if not before:
        return ""
    fixed = len(before - after)
    return f"{round(100 * fixed / len(before))}% ({fixed} of {len(before)} fixed since {_md(base.get('date'))})"


def preview_html(html: str, images: list[tuple[str, bytes]]) -> str:
    """Same page with the cid: pictures inlined, so it opens correctly in a browser."""
    for cid, blob in images:
        html = html.replace(f'src="cid:{cid}"', f'src="data:image/png;base64,{base64.b64encode(blob).decode()}"')
    return html
