"""Snapshot-style emails for the PC2 Cron Chain (PREVIEW BUILD - not wired into chain.py).

Every builder returns (subject, html, text). Inputs are the chain's own saved data (status dict, overnight/health json),
so nothing here re-reads Excel or the bots. CHAIN_REPORT.txt / WHAT_HAPPENED.txt on disk are NOT changed by this module.
"""
from __future__ import annotations

import re
from datetime import datetime
from html import escape

FONT = "Segoe UI, Arial, Helvetica, sans-serif"
INK, MUTED, LINE, PAGE = "#0F172A", "#64748B", "#E2E8F0", "#F1F5F9"
TONES = {   # header band / callout colours
    "ok": ("#065F46", "#D1FAE5", "#047857"),
    "look": ("#92400E", "#FEF3C7", "#B45309"),
    "fail": ("#991B1B", "#FEE2E2", "#B91C1C"),
    "info": ("#1E3A8A", "#DBEAFE", "#1D4ED8"),
}
CRON_NAMES = {"privatecompany2_collection": "PrivateCompany2 Collection", "auth_inhouse_cron": "Auth Inhouse", "auth_cron": "Auth Cron",
              "privatecompany2_mailin": "PrivateCompany2 Mail-In"}


# ----------------------------------------------------------------------------- small helpers
def _t(iso) -> str:
    """'2026-11-23T06:34:54' -> '6:34 AM'."""
    try:
        return datetime.fromisoformat(str(iso)).strftime("%I:%M %p").lstrip("0")
    except (TypeError, ValueError):
        return ""


def _span(a, b) -> str:
    """6:34 AM, 7:09 AM -> '6:34-7:09 AM'."""
    x, y = _t(a), _t(b)
    if x and y and x[-2:] == y[-2:]:
        return f"{x[:-3]}-{y}"
    return f"{x}-{y}" if x and y else x or y


def _sub(main: str, small: str) -> str:
    return f'<b>{escape(main)}</b><div style="font-size:12px;color:{MUTED};margin-top:2px;">{escape(small)}</div>'


def _day(iso) -> str:
    try:
        return datetime.fromisoformat(str(iso)).strftime("%a %m/%d")
    except (TypeError, ValueError):
        return datetime.now().strftime("%a %m/%d")


def _money(v) -> str:
    try:
        return f"${float(v):,.2f}"
    except (TypeError, ValueError):
        return "-"


def _n(v) -> str:
    try:
        return f"{int(float(v)):,}"
    except (TypeError, ValueError):
        return "-"


def _mins(v) -> str:
    try:
        m = float(v)
    except (TypeError, ValueError):
        return ""
    return f"{int(m // 60)}h {int(m % 60):02d}m" if m >= 60 else f"{m:.0f} min"


def short_paths(s: str) -> str:
    """Drop folder paths from a message, keep the file name: C:\\...\\Workbook.xlsx -> Workbook.xlsx."""
    s = re.sub(r"'?[A-Za-z]:\\\\?(?:[^\\'\"]+\\\\?)+([^\\'\"]+?)'?(?=[\s,;)'\"]|$)", r"\1", str(s))
    return s.replace("\\\\", "\\")


def clean_error(s: str) -> str:
    s = short_paths(str(s or "")).strip()
    for junk in ("Refresh failed - chain stopped here (hard stop) - the refresh bot said: ", "exit code 1; last_run_status result=FAIL error="):
        s = s.replace(junk, "")
    return s[:1].upper() + s[1:] if s else s


# ----------------------------------------------------------------------------- building blocks (inline styles = email safe)
def chip(text: str, tone: str) -> str:
    ink, bg, _ = TONES[tone]
    return (f'<span style="display:inline-block;padding:2px 9px;border-radius:10px;background:{bg};color:{ink};'
            f'font-size:12px;font-weight:700;white-space:nowrap;">{escape(text)}</span>')


def callout(title: str, lines: list[str], tone: str) -> str:
    ink, bg, bar = TONES[tone]
    items = "".join(f'<div style="margin-top:6px;line-height:1.45;">{ln}</div>' for ln in lines)
    return (f'<div style="margin:0 0 18px;padding:12px 14px;background:{bg};border-left:4px solid {bar};border-radius:6px;color:{ink};">'
            f'<div style="font-weight:700;font-size:14px;">{escape(title)}</div>{items}</div>')


def tiles(items: list[tuple[str, str, str]]) -> str:
    """(label, value, small note). Counts/money first, % last (standing KPI rule) - callers pass them in that order.
    inline-block so they wrap two-per-row on a phone; Outlook desktop simply stacks them."""
    cells = "".join(
        f'<div style="display:inline-block;vertical-align:top;width:118px;margin:0 8px 8px 0;border:1px solid {LINE};'
        f'border-radius:8px;padding:9px 11px;">'
        f'<div style="font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:{MUTED};">{escape(lbl)}</div>'
        f'<div style="font-size:21px;font-weight:700;color:{INK};margin-top:2px;white-space:nowrap;">{escape(val)}</div>'
        f'<div style="font-size:12px;color:{MUTED};margin-top:2px;">{escape(note)}</div></div>'
        for lbl, val, note in items)
    return f'<div style="margin:0 0 6px;">{cells}</div>'


def section(title: str) -> str:
    return (f'<div style="font-size:11px;font-weight:700;letter-spacing:.07em;text-transform:uppercase;color:{MUTED};'
            f'margin:18px 0 6px;">{escape(title)}</div>')


def table(headers: list[str], rows: list[list[str]], right: set[int] = frozenset()) -> str:
    """Cells are already-escaped HTML. `right` = column indexes aligned right (numbers)."""
    th = "".join(f'<th style="padding:7px 9px;font-size:12px;color:{MUTED};text-align:{"right" if i in right else "left"};'
                 f'border-bottom:1px solid {LINE};white-space:nowrap;">{escape(h)}</th>' for i, h in enumerate(headers))
    body = ""
    for r in rows:
        body += "<tr>" + "".join(
            f'<td style="padding:7px 9px;border-bottom:1px solid {LINE};text-align:{"right" if i in right else "left"};'
            f'{"white-space:nowrap;" if i in right else ""}vertical-align:top;">{c}</td>' for i, c in enumerate(r)) + "</tr>"
    return (f'<div style="overflow-x:auto;"><table cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;'
            f'font-size:14px;color:{INK};"><tr>{th}</tr>{body}</table></div>')


def page(tone: str, title: str, subtitle: str, body: str, footer: str = "") -> str:
    ink, bg, bar = TONES[tone]
    foot = f'<div style="margin-top:18px;font-size:12px;color:{MUTED};line-height:1.5;">{footer}</div>' if footer else ""
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:12px;background:{PAGE};font-family:{FONT};color:{INK};">
<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;max-width:760px;margin:0 auto;background:#fff;border:1px solid {LINE};border-radius:10px;overflow:hidden;">
<tr><td style="padding:16px 20px;background:{bg};border-top:5px solid {bar};">
  <div style="font-size:19px;font-weight:700;color:{ink};">{escape(title)}</div>
  <div style="font-size:13px;color:{ink};opacity:.85;margin-top:4px;">{escape(subtitle)}</div>
</td></tr>
<tr><td style="padding:16px 20px 20px;">{body}{foot}</td></tr>
</table></body></html>"""


def _text(title: str, subtitle: str, blocks: list[tuple[str, list[str]]]) -> str:
    out = [title, subtitle, ""]
    for head, lines in blocks:
        if not lines:
            continue
        out.append(head.upper())
        out += [f"  {ln}" for ln in lines]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def _strip(html_s: str) -> str:
    return re.sub(r"<[^>]+>", "", html_s)


# ----------------------------------------------------------------------------- 1. daily chain report (PASS)
def _cron_rows(rh_rows: list[dict]) -> list[dict]:
    return [r for r in rh_rows if r.get("step") in ("privatecompany2_collection", "auth_inhouse_cron", "auth_cron")]


def _heads_up(st: dict) -> tuple[list[str], list[str]]:
    """(action items that need Owner, routine info notes)."""
    out, info = [], []
    e2 = st.get("e2") or {}
    if e2.get("needs_review"):
        out.append(f"PrivateCompany2 Mail-In: loan {', '.join(e2['needs_review'])} needs review - check PrivateCompany2 Payment History first; don't re-run.")
    for i in st.get("incomplete") or []:
        out.append(f"{i.get('bot_name') or i.get('bot_id')}: {_n(i.get('never'))} of {_n(i.get('total'))} rows never attempted.")
    ar = st.get("auto_resume") or {}
    if int(ar.get("used") or 0):
        info.append(f"A refresh failed and was retried automatically ({ar['used']} of {ar.get('max', '?')} retries used).")
    xo = (st.get("excel_autoopen") or {}).get("line") or ""
    if xo and "already open" not in xo:
        info.append(xo)
    return out, info


def chain_ok(st: dict, rh_rows: list[dict]) -> tuple[str, str, str]:
    crons = _cron_rows(rh_rows)
    paid = sum(int(r.get("paid_count") or 0) for r in crons)
    money = sum(float(r.get("paid_amount") or 0) for r in crons)
    e2 = st.get("e2") or {}
    day = _day(st.get("started"))
    heads, info = _heads_up(st)
    tone = "look" if heads else "ok"
    title = f"PC2 Cron Chain - {day} - " + ("Done, with notes" if heads else "All done OK")
    sub = f"Started {_t(st.get('started'))} | Finished {_t(st.get('finished'))} | {st.get('host') or 'HUB-PC'}"
    worked = sum(int(r.get("worked") or 0) for r in crons)
    decl = sum(int(r.get("declined") or 0) for r in crons)
    tl = [("Collected", f"${money:,.0f}", "3 crons"), ("Payments", _n(paid), f"of {_n(worked)} worked")]
    if e2.get("posted") is not None:
        tl.append(("Mail-In posted", _money(e2.get("posted_total")), f"{e2.get('posted')} loan(s)"))
    if paid + decl:
        tl.append(("Approval", f"{paid / (paid + decl) * 100:.1f}%", "paid / (paid + declined)"))
    rows = []
    for r in crons:
        rows.append([_sub(r["step_label"], f"{_span(r.get('started'), r.get('finished'))} | {_n(r.get('worked'))} on list"),
                     f"<b>{_n(r.get('paid_count'))}</b>", f"<b>{_money(r.get('paid_amount'))}</b>", _n(r.get("declined")), _n(r.get("errors"))])
    rows.append([_sub("Total", f"{_n(worked)} on list"), f"<b>{_n(paid)}</b>", f"<b>{_money(money)}</b>", _n(decl),
                 _n(sum(int(r.get("errors") or 0) for r in crons))])
    body = (callout("Needs your attention" if heads else "Nothing to do", [escape(h) for h in heads] or ["Everything ran and finished."], tone)
            + (f'<div style="margin:-8px 0 14px;font-size:13px;color:{MUTED};">Heads-up: ' + escape(" | ".join(info)) + "</div>" if info else "")
            + tiles(tl) + section("The three crons")
            + table(["Cron", "Paid", "$", "Declined", "Errors"], rows, right={1, 2, 3, 4}))
    end = []
    if e2.get("enabled"):
        posted = e2.get("posted")
        end.append(["<b>PrivateCompany2 Mail-In</b>", chip(e2.get("result") or "-", "ok" if str(e2.get("result")).startswith("PASS") else "look"),
                    escape(f"Posted {posted or 0} of {e2.get('qualify') or 0} ({_money(e2.get('posted_total') or 0)})" if posted is not None
                           else f"{e2.get('candidates') or 0} candidate(s), {e2.get('qualify') or 0} qualified - nothing to post")])
    if end:
        body += section("After the crons") + table(["Step", "Result", "What happened"], end)
    footer = f"Run {escape(str(st.get('run_id')))} | Full details: CHAIN_REPORT.txt in the run folder. Nothing was uploaded to the dialer."
    subject = f"PC2 Chain {'OK' if not heads else 'WARNING'} {day} - ${money:,.0f} collected, {paid} payments" + (" - see notes" if heads else "")
    text = _text(title, sub, [("Needs your attention" if heads else "Nothing to do", heads or ["Everything ran and finished."]),
                              ("Heads-up", info),
                              ("Totals", [f"Collected ${money:,.2f} from {paid} payments ({_n(worked)} accounts worked)"]),
                              ("The three crons", [f"{r['step_label']}: {_n(r.get('paid_count'))} paid, {_money(r.get('paid_amount'))}, "
                                                   f"{_n(r.get('declined'))} declined, {_n(r.get('errors'))} errors "
                                                   f"({_t(r.get('started'))}-{_t(r.get('finished'))})" for r in crons]),
                              ("After the crons", [_strip(r[0]) + ": " + _strip(r[2]) for r in end])])
    return subject, page(tone, title, sub, body, footer), text


# ----------------------------------------------------------------------------- 2. chain FAILED / INCOMPLETE / DID NOT START
def _checklist(st: dict, steps_cfg: list[dict]) -> list[list[str]]:
    by = {s["id"]: s for s in st.get("steps") or []}
    rows = []
    for sc in steps_cfg:
        sid, name = sc["id"], sc.get("name") or CRON_NAMES.get(sc["id"], sc["id"])
        parts = [("Refresh", by.get(f"{sid}_refresh")), ("Export", by.get(f"{sid}_export")), ("Bot", by.get(f"{sid}_wait") or by.get(f"{sid}_start"))]
        cells = []
        for lab, s in parts:
            if s is None:
                cells.append(f'<span style="color:{MUTED};">- not reached</span>')
            elif s.get("status") in ("pass", "done"):
                cells.append(f'<span style="color:{TONES["ok"][2]};font-weight:700;">OK</span>')
            elif s.get("status") == "skipped":
                cells.append(f'<span style="color:{MUTED};">skipped</span>')
            elif s.get("status") == "fail":
                cells.append(f'<span style="color:{TONES["fail"][2]};font-weight:700;">x failed</span>')
            else:
                cells.append(escape(str(s.get("status"))))
        rows.append([f"<b>{escape(name)}</b>"] + cells)
    return rows


def chain_stopped(st: dict, steps_cfg: list[dict], kind: str, error: str, failed_label: str) -> tuple[str, str, str]:
    """kind: FAILED | INCOMPLETE | DID NOT START."""
    day = _day(st.get("started"))
    when = _t(st.get("finished")) or datetime.now().strftime("%I:%M %p").lstrip("0")
    tone = "look" if kind == "INCOMPLETE" else "fail"
    title = f"PC2 Cron Chain {'STOPPED' if kind == 'FAILED' else kind} - {day}"
    sub = f"at {when} | {st.get('host') or 'HUB-PC'}"
    why = clean_error(error)
    used = int((st.get("auto_resume") or {}).get("used") or 0)
    lines = [f"<b>Stopped at:</b> {escape(clean_error(failed_label))}", f"<b>Why:</b> {escape(why)}"]
    for i in st.get("incomplete") or []:
        lines.append(escape(f"{i.get('bot_name') or i.get('bot_id')}: {_n(i.get('never'))} of {_n(i.get('total'))} rows were never attempted"
                            + (f" ({i.get('pct')}%)" if i.get("pct") is not None else "")))
    if used:
        lines.append(f"It already retried automatically {used} time(s) before stopping.")
    todo = ["1. Fix the cause above.",
            "2. Press <b>Start Chain</b> in the panel (or double-click run_chain.bat). Finished crons are skipped.",
            "3. A cron that started but didn't finish is <b>never restarted by itself</b> - check its results first.",
            "4. A bot that was still running is left running - leave it or stop it yourself."]
    body = (callout("What stopped", lines, tone) + callout("What to do", todo, "info")
            + section("Where each cron got to") + table(["Cron", "Refresh", "Export", "Bot"], _checklist(st, steps_cfg)))
    footer = "Attached: CHAIN_REPORT.txt and WHAT_HAPPENED.txt (the full step-by-step detail). " \
             f"Run {escape(str(st.get('run_id')))}. " + ("Nothing else was retried." if used else "Nothing was retried.")
    subject = f"PC2 Chain {'STOPPED' if kind == 'FAILED' else kind} {day} - {clean_error(failed_label)[:70]}"
    text = _text(title, sub, [("What stopped", [f"Stopped at: {clean_error(failed_label)}", f"Why: {why}"]),
                              ("What to do", [_strip(t) for t in todo])])
    return subject, page(tone, title, sub, body, footer), text


# ----------------------------------------------------------------------------- 3. E2 PrivateCompany2 Mail-In alert
_SKIP_WORDS = {"SKIP - not on today's PrivateCompany2 Collection Cron": "Not on today's PrivateCompany2 Collection list",
               "SKIP - PrivateCompany2 status error (not declined)": "PrivateCompany2 shows an error, not a decline"}


def e2_alert(e2: dict, run_id: str, day_iso: str) -> tuple[str, str, str]:
    day = _day(day_iso)
    review = [str(x) for x in e2.get("needs_review") or []]
    not_posted = {str(k): v for k, v in (e2.get("bot_statuses") or {}).items()}
    posted_rows, review_rows = [], []
    for w in e2.get("would_post") or []:
        m = re.match(r"(\S+)\s+([\d.]+)\s+(.*?)\s*\(Quote (\S+)\)", str(w))
        loan, amt, store, quote = (m.groups() if m else (str(w), "", "", ""))
        st = not_posted.get(loan)
        if loan in review:
            res = chip("Needs review", "fail")
        elif st:
            res = chip(st.replace("_", " ").title(), "look")
        else:
            res = chip("Posted OK", "ok")
        (review_rows if loan in review else posted_rows).append([_sub(f"Loan {loan}", f"Quote {quote} | {store}"), _money(amt), res])
    skip_rows = []
    for why, items in (e2.get("skips") or {}).items():
        for it in items:
            q, loan, amt = (str(it).split("/") + ["", "", ""])[:3]
            skip_rows.append([_sub(f"Quote {q}", f"Loan {loan}" if loan not in ("-", "") else "no loan"),
                              _money(amt) if amt not in ("-", "") else "-",
                              escape(_SKIP_WORDS.get(why, why.replace("SKIP - ", "").capitalize()))])
    is_review = bool(review)
    tone = "fail" if is_review or str(e2.get("result")).startswith("FAIL") else "look"
    head = (f"{len(review)} payment{'s' if len(review) != 1 else ''} need{'s' if len(review) == 1 else ''} review" if is_review
            else f"{e2.get('result')}")
    title = f"PrivateCompany2 Mail-In - {head}"
    sub = f"{day} | PC2 Cron Chain end step (the crons' own results are not affected)"
    if is_review:
        amt = next((re.match(r"\S+\s+([\d.]+)\s+(.*?)\s*\(Quote (\S+)\)", str(w)) for w in e2.get("would_post") or [] if str(w).split()[0] in review), None)
        lines = [f"<b>Loan {escape(', '.join(review))}</b>" + (f" - {_money(amt.group(1))}, {escape(amt.group(2))}, Quote {escape(amt.group(3))}" if amt else ""),
                 "Check <b>PrivateCompany2 Payment History</b> for this loan before anything else.", "<b>Do not re-run</b> the Mail-In - it could pay twice."]
    else:
        lines = [escape(clean_error(e2.get("detail") or "")) or "See the details below."]
    body = callout("Do this first", lines, tone) + tiles([
        ("Posted", _n(e2.get("posted") or 0), _money(e2.get("posted_total") or 0)),
        ("Needs review", _n(len(review)), "check before anything"),
        ("Skipped", _n(len(skip_rows)), "not eligible today"),
        ("Candidates", _n(e2.get("candidates")), f"{_n(e2.get('qualify'))} qualified")])
    if review_rows or posted_rows:
        body += section("Payments sent to the bot") + table(["Loan", "Amount", "Result"], review_rows + posted_rows, right={1})
    if skip_rows:
        body += section("Skipped (nothing was charged)") + table(["Quote", "Amount", "Why"], skip_rows, right={1})
    for d in e2.get("sheet_python_diffs") or []:
        body += callout("Sheet and Python disagreed", [escape(str(d))], "look")
    footer = f"Run {escape(str(run_id))}. The sheet was backed up before writing; full detail is in CHAIN_REPORT.txt."
    subject = f"PC2 Chain - Mail-In: {head} ({day})"
    text = _text(title, sub, [("Do this first", [_strip(x) for x in lines]),
                              ("Payments sent to the bot", [" | ".join(_strip(c) for c in r) for r in review_rows + posted_rows]),
                              ("Skipped", [" | ".join(_strip(c) for c in r) for r in skip_rows])])
    return subject, page(tone, title, sub, body, footer), text






# ----------------------------------------------------------------------------- 5. overnight report
def overnight(rep: dict) -> tuple[str, str, str]:
    secs = rep.get("sections") or []
    look = [s for s in secs if s.get("status") != "OK"]
    tone = "look" if look else "ok"
    title = "Overnight report - " + (f"{len(look)} to look at" if look else "all clear OK")
    sub = f"{rep.get('when')} | covers {rep.get('since')} -> now | {rep.get('pc')}"
    rows = [[f"<b>{escape(s.get('name', ''))}</b>", chip(s.get("status", ""), "ok" if s.get("status") == "OK" else "look"),
             escape(clean_error(s.get("detail", "")))] for s in look + [s for s in secs if s.get("status") == "OK"]]
    body = (callout("Look at these", [f"<b>{escape(s['name'])}:</b> {escape(clean_error(s.get('detail', '')))}" for s in look], "look") if look
            else callout("Nothing to do", ["Everything overnight finished normally."], "ok"))
    body += section("Everything checked") + table(["What", "Status", "Detail"], rows)
    footer = "This report only reads logs - it never starts, stops or restarts anything."
    subject = f"Overnight report - {len(look)} to look at ({_day(rep.get('date'))})" if look else f"Overnight report - all clear OK ({_day(rep.get('date'))})"
    return subject, page(tone, title, sub, body, footer), _text(title, sub, [("Look at these", [f"{s['name']}: {clean_error(s.get('detail', ''))}" for s in look])])


# ----------------------------------------------------------------------------- 6. 4:45 morning health check
def _health_detail(c: dict) -> str:
    d = clean_error(c.get("detail", ""))
    if c.get("name") == "console processes" and c.get("old") is not None:
        return f"{sum((c.get('counts') or {}).values())} console windows open, {len(c['old'])} older than 30 min (report only - nothing was closed)"
    return d if len(d) <= 160 else d[:157] + "..."


def health(data: dict) -> tuple[str, str, str]:
    res = data.get("result")
    tone = {"PASS": "ok", "WARN": "look"}.get(res, "fail")
    bad = [c for c in data.get("checks") or [] if c.get("status") != "PASS"]
    title = f"4:45 health check - {res}" + ("" if bad else " OK")
    sub = f"{data.get('when')} | {data.get('pc')} | before the 5:05 AM chain"
    rows = [[f"<b>{escape(c['name'])}</b>", chip(c["status"], {"PASS": "ok", "WARN": "look"}.get(c["status"], "fail")), escape(_health_detail(c))]
            for c in bad + [c for c in data.get("checks") or [] if c.get("status") == "PASS"]]
    body = callout("What it means", [escape(data.get("what_it_means", ""))], tone) + section("Checks") + table(["Check", "Status", "Detail"], rows)
    footer = "Nothing was started - this check never starts, queues or restarts a bot."
    subject = f"4:45 health check {res} - " + (", ".join(c["name"] for c in bad) if bad else "all clear") + f" ({_day(data.get('at'))})"
    return subject, page(tone, title, sub, body, footer), _text(title, sub, [("What it means", [data.get("what_it_means", "")]),
                                                                              ("Not passing", [f"{c['name']}: {_health_detail(c)}" for c in bad])])


# ----------------------------------------------------------------------------- 7. anything else (watchdog, weekend chain, ...)
def generic(subject: str, body_text: str) -> tuple[str, str, str]:
    s = subject.upper()
    tone = "fail" if any(w in s for w in ("FAIL", "STOP", "DID NOT", "WATCHDOG")) else "look" if any(w in s for w in ("INCOMPLETE", "WARN", "LOOK")) else "ok"
    paras = [p.strip() for p in short_paths(body_text).split("\n\n") if p.strip()]
    body = "".join(f'<p style="margin:0 0 12px;line-height:1.5;white-space:pre-wrap;">{escape(p)}</p>' for p in paras)
    return subject, page(tone, subject, datetime.now().strftime("%a %m/%d %I:%M %p"), body), body_text
