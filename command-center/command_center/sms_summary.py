"""Compact per-bot SMS overviews plus a folder-tree Work Log.

Error on the phone means mechanical/unknown only. Named outcomes (recording
no longer exists, no card on file, zero-pays) are counted separately. Dollar tallies
follow Apply to PrivateCompany1: parse amount, sum rows that went through.

Work Log layout (same idea as Bot Victories Log):
  Work Log/
    How to use.txt
    Summary.txt                 <- grouped rollup, not a data dump
    Runs/<Bot>/<YYYY-MM-DD>/<HHMMSS>/
      Overview.txt, Metrics.csv, Run.json, Pointers.txt
    System/index.json           <- catalog, ignore unless rebuilding
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

_HUB_PROJECT = Path(
    r"C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test"
)

logger = logging.getLogger(__name__)

AUTH_REASON_LABELS = {
    "NO_PAYMENT_METHOD": "no payment method",
    "NO_CREDIT_CARD": "no card on file",
    "NO_PAPER_CHECK": "no paper check on file",
    "PAYMENT_ALREADY_TODAY": "payment already today",
    "RECENT_PAYMENT": "recent payment",
    "RECENT_REFUND": "recent refund",
    "ALREADY_PROCESSED_TODAY": "already processed today",
    "DUPLICATE_GATEWAY": "duplicate gateway",
    "CARD_EXPIRED": "card expired",
    "CARD_INVALID": "invalid card",
    "DECLINED_ISSUER": "issuer declined",
    "AUTH_GATEWAY_OTHER": "auth gateway",
    "BROWSER_ERROR": "browser",
    "TIMEOUT": "timeout",
    "EDIT_DECLINED": "edit declined",
    "EDIT_PROCESSED": "edit processed",
    "AMOUNT_EXCEEDS_LIMIT": "amount over cap limited price",
}

AUTH_RECENT_OR_TODAY = frozenset({"RECENT_PAYMENT", "PAYMENT_ALREADY_TODAY"})

UPLOAD_MSG_RULES: tuple[tuple[str, str], ...] = (
    ("recording no longer exists", "recording no longer exists"),
    ("403", "recording no longer exists"),
    ("forbidden", "recording no longer exists"),
    ("404", "recording no longer exists"),
    ("download failed", "recording no longer exists"),
    ("missing loan id", "missing link"),
    ("missing link", "missing link"),
    ("could not open upload form", "upload form failed"),
    ("upload failed", "upload failed"),
    ("chrome session", "error"),
)


@dataclass
class Overview:
    bot: str
    title: str
    workers: int
    elapsed_sec: float
    rows_total: int
    rows_success: int
    rows_error: int
    metrics: list[tuple[str, int, float | None]] = field(default_factory=list)
    amount_file: float = 0.0
    amount_went_through: float = 0.0
    zero_pays: int | None = None
    complete_csv: str = ""
    run_folder: str = ""
    sms_lines: list[str] = field(default_factory=list)
    sms_metrics_error: str = ""


def parse_amount(raw: Any) -> float:
    text = str(raw or "0").replace(",", "").replace("$", "").strip()
    if not text:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


def _row_status(row: dict) -> str:
    return str(row.get("status") or row.get("Status") or "").strip().lower()


def _row_message(row: dict) -> str:
    return str(
        row.get("message")
        or row.get("Message")
        or row.get("error_detail")
        or row.get("reason_detail")
        or ""
    )


def _elapsed_label(elapsed_seconds: float) -> str:
    total = max(0, int(elapsed_seconds))
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _parse_elapsed_seconds(raw: Any) -> int | None:
    text = str(raw or "").strip().lower()
    if not text:
        return None
    total = 0
    matched = False
    for value, unit in re.findall(r"(\d+)\s*([hms])", text):
        matched = True
        n = int(value)
        if unit == "h":
            total += n * 3600
        elif unit == "m":
            total += n * 60
        else:
            total += n
    if matched:
        return total
    if text.isdigit():
        return int(text)
    return None


def _money(value: float) -> str:
    return f"${float(value):,.2f}"


def _safe_name(name: str) -> str:
    cleaned = "".join(c if c not in '<>:"/\\|?*' else "_" for c in (name or "").strip())
    return cleaned.strip(" .") or "Unknown"


def _work_log_roots() -> list[Path]:
    roots = [hub_root() / "Results" / "Work Log"]
    hub = _HUB_PROJECT / "Results" / "Work Log"
    try:
        if _HUB_PROJECT.is_dir() and hub.resolve() != roots[0].resolve():
            roots.append(hub)
    except OSError:
        if _HUB_PROJECT.is_dir():
            roots.append(hub)
    return roots


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def estimate_eta_seconds(bot: str, rows_total: int | None = None, *, limit: int = 5) -> int | None:
    """Best-effort ETA from recent Work Log history for this bot."""
    samples: list[tuple[int, int]] = []
    host = _hostname()
    for root in _work_log_roots():
        index_path = root / "System" / "index.json"
        if not index_path.is_file():
            continue
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for entry in reversed(list(data.get("runs") or [])):
            if str(entry.get("bot") or "") != str(bot or ""):
                continue
            run_id = str(entry.get("run_id") or "")
            if host and "__" in run_id and f"__{host}" not in run_id:
                continue
            elapsed = entry.get("elapsed_sec")
            if elapsed is None:
                elapsed = _parse_elapsed_seconds(entry.get("elapsed"))
            try:
                sec = int(elapsed or 0)
                count = int(entry.get("rows_total") or 0)
            except (TypeError, ValueError):
                continue
            if sec <= 0:
                continue
            samples.append((sec, count))
            if len(samples) >= limit:
                break
        if samples:
            break
    if not samples:
        return None
    if rows_total and rows_total > 0:
        per_row = [sec / max(count, 1) for sec, count in samples]
        per_row.sort()
        median = per_row[len(per_row) // 2]
        return max(30, int(round(median * rows_total)))
    elapsed_only = sorted(sec for sec, _count in samples)
    return elapsed_only[len(elapsed_only) // 2]


def format_start_sms(bot: str, input_name: str, eta_seconds: int | None) -> str:
    lines = [f"{(bot or 'Bot').strip()} STARTED", f"File: {(input_name or '').strip() or '(unknown)'}"]
    if eta_seconds is None:
        lines.append("ETA: estimate unavailable")
    else:
        lines.append(f"ETA: about {_elapsed_label(eta_seconds)}")
    return "\n".join(lines)


def _count_status(results: list[dict], *names: str) -> int:
    wanted = {n.lower() for n in names}
    return sum(1 for row in results if _row_status(row) in wanted)


def _bucket_messages(results: list[dict], rules: tuple[tuple[str, str], ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in results:
        if _row_status(row) not in {"error", "failed", "failure"}:
            continue
        low = _row_message(row).lower()
        label = "error"
        for needle, name in rules:
            if needle in low:
                label = name
                break
        counts[label] = counts.get(label, 0) + 1
    return counts


def _reason_counts_for(results: list[dict], statuses: set[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    wanted = {s.lower() for s in statuses}
    for row in results:
        if _row_status(row) not in wanted:
            continue
        code = str(row.get("reason_code") or "").strip()
        if not code:
            continue
        counts[code] = counts.get(code, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def _reason_count_sum_for(
    results: list[dict], statuses: set[str]
) -> dict[str, tuple[int, float]]:
    """Count and dollar sum per reason_code for rows matching statuses."""
    wanted = {s.lower() for s in statuses}
    out: dict[str, tuple[int, float]] = {}
    for row in results:
        if _row_status(row) not in wanted:
            continue
        code = str(row.get("reason_code") or "").strip() or "_other"
        count, amt = out.get(code, (0, 0.0))
        count += 1
        amt = round(amt + parse_amount(row.get("amount") or row.get("Amount")), 2)
        out[code] = (count, amt)
    return dict(sorted(out.items(), key=lambda item: (-item[1][0], item[0])))


def _metric_amount(count: int, amount: float) -> float | None:
    if not count:
        return None
    return amount if amount else None


def _count_and_sum_for_codes(
    results: list[dict], statuses: set[str], codes: set[str]
) -> tuple[int, float]:
    wanted = {s.lower() for s in statuses}
    wanted_codes = set(codes)
    n = 0
    total = 0.0
    for row in results:
        if _row_status(row) not in wanted:
            continue
        if str(row.get("reason_code") or "").strip() not in wanted_codes:
            continue
        n += 1
        total += parse_amount(row.get("amount") or row.get("Amount"))
    return n, round(total, 2)


def _add_metric(
    metrics: list[tuple[str, int, float | None]],
    name: str,
    count: int,
    amount: float | None = None,
) -> None:
    if count:
        metrics.append((name, count, amount))


def _sum_amount_for(results: list[dict], statuses: set[str]) -> float:
    total = 0.0
    for row in results:
        if _row_status(row) in statuses:
            total += parse_amount(row.get("amount") or row.get("Amount"))
    return round(total, 2)


def _file_amount(results: list[dict]) -> float:
    return round(
        sum(parse_amount(row.get("amount") or row.get("Amount")) for row in results), 2
    )


def build_overview(
    bot: str,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    *,
    complete_csv: str = "",
    run_folder: str = "",
) -> Overview:
    results = list(results or [])
    key = (bot or "").strip()
    builders = {
        "PrivateCompany2 Upload Bot New": _overview_upload,
        "PrivateCompany2 Upload New Recording Bot": _overview_upload,
        "Auth Cron": _overview_auth,
        "Auth Inhouse Cron": _overview_auth_inhouse,
        "PrivateCompany2 Collection Cron": _overview_collection,
        "Apply to PrivateCompany1": _overview_apply,
        "PrivateCompany2 Loan Mod": _overview_loan_mod,
        "PrivateCompany3 Policy Conversion": _overview_privatecompany3,
        "PrivateCompany1 New Sale Conversions": _overview_newsale,
        "PrivateCompany2 Disable Autopay": _overview_disable,
        "PrivateCompany1 Bring Inhouse": _overview_bih,
        "PrivateCompany1 Cancellation Cron": _overview_cancel,
        "Remove Processed Payments Bot": _overview_clark,
        "Clark Kent": _overview_clark,
        "Clark Kent Bot": _overview_clark,
        "Remove Unprocessed Payments": _overview_unprocessed,
        "CRMPC2 Payment Source Match": _overview_crmpc2,
        "PrivateCompany1 Apply Pay Source_": _overview_apply_pay,
        "PrivateCompany1 Apply Pay Source": _overview_apply_pay,
        "NEW CONVERSION BOT": _overview_newconv,
        "Remove PaperCheck Bot": _overview_remove_papercheck,
    }
    fn = builders.get(key) or _overview_generic
    ov = fn(results, elapsed_seconds, int(worker_count or 1))
    ov.bot = key or ov.bot
    ov.complete_csv = complete_csv
    ov.run_folder = run_folder
    return ov


def format_sms(ov: Overview) -> str:
    lines = [
        ov.title,
        f"{ov.workers}w | {_elapsed_label(ov.elapsed_sec)}",
        f"{ov.rows_total} total",
    ]
    if ov.amount_file and ov.bot in {
        "Apply to PrivateCompany1",
        "Auth Cron",
        "Auth Inhouse Cron",
        "PrivateCompany2 Collection Cron",
        "PrivateCompany2 Loan Mod",
    }:
        lines[-1] = f"{ov.rows_total} total | {_money(ov.amount_file)} file"
    bits: list[str] = []
    chunk: list[str] = []

    def flush_chunk() -> None:
        if chunk:
            lines.append(" | ".join(chunk))
            chunk.clear()

    for name, count, amount in ov.metrics:
        if name == "_nl":
            flush_chunk()
            continue
        if amount is not None:
            chunk.append(f"{count} {name} ({_money(amount)})")
        else:
            chunk.append(f"{count} {name}")
        if len(chunk) >= 3:
            flush_chunk()
    flush_chunk()
    lines.extend(ov.sms_lines)
    return "\n".join(lines)


_HOW_TO_USE = """COMMAND CENTER WORK LOG — How to use
====================================

LOCATION
  Results\\Work Log\\   (next to Command Center, and a copy on the hub)


WHAT TO OPEN (you only need these)
  Summary.txt     — rollup grouped by bot, newest first
  Runs\\           — one folder per bot, then date, then that run


EACH RUN FOLDER
  Runs\\<Bot>\\<YYYY-MM-DD>\\<HHMMSS>\\
    Overview.txt   — same text as the finish SMS
    Metrics.csv    — named counts and dollars for this run only
    Pointers.txt   — COMPLETE CSV + Results folder for this run
    Run.json       — machine copy of the same facts


SYSTEM FOLDER
  Catalog used to rebuild Summary.txt — ignore unless debugging.


OLD FILES
  If you still see all_runs.csv, summaries\\, details\\, or by-bot\\
  those were the first dump layout. New runs go under Runs\\ instead.
"""


def record_work_log(ov: Overview, *, sms_sent: bool, sms_body: str) -> None:
    """Write one run packet under Runs\\<Bot>\\<date>\\<time>\\. Never raises."""
    try:
        now = datetime.now()
        latest = Path(ov.run_folder) if ov.run_folder else _latest_run_folder(ov.bot)
        stamp = latest.name if latest is not None else now.strftime("%Y%m%d_%H%M%S")
        machine = socket.gethostname()
        run_id = f"{stamp}__{_safe_name(ov.bot)}__{_safe_name(machine)}"
        if latest is not None:
            ov.run_folder = str(latest)
            if not ov.complete_csv:
                ov.complete_csv = _complete_csv_in(latest)
        date, time_key = _stamp_date_time(stamp, now)
        attempted = max(ov.rows_total, 1)
        success_rate = round(ov.rows_success / attempted, 4)
        top_issue = ""
        top_count = 0
        skip = {
            "uploaded",
            "processed",
            "new posted",
            "captured",
            "applied",
            "completed",
            "converted",
            "disabled",
            "updated",
            "removed",
            "scraped",
            "matched",
        }
        for name, count, _amount in ov.metrics:
            if name.lower() in skip:
                continue
            if count > top_count:
                top_issue, top_count = name, count
        metrics = [
            {
                "metric": name,
                "count": count,
                "amount": None if amount is None else round(float(amount), 2),
            }
            for name, count, amount in ov.metrics
        ]
        packet = {
            "run_id": run_id,
            "finished_at": now.isoformat(timespec="seconds"),
            "date": date,
            "time": time_key,
            "bot": ov.bot,
            "machine": machine,
            "user": os.environ.get("USERNAME") or os.environ.get("USER") or "",
            "workers": ov.workers,
            "elapsed_sec": int(ov.elapsed_sec),
            "elapsed": _elapsed_label(ov.elapsed_sec),
            "rows_total": ov.rows_total,
            "rows_success": ov.rows_success,
            "rows_error": ov.rows_error,
            "success_rate": success_rate,
            "amount_file": round(ov.amount_file, 2),
            "amount_went_through": round(ov.amount_went_through, 2),
            "zero_pays": ov.zero_pays,
            "top_issue": top_issue,
            "top_issue_count": top_count if top_issue else 0,
            "sms_sent": bool(sms_sent),
            "complete_csv": ov.complete_csv,
            "results_folder": ov.run_folder,
            "metrics": metrics,
            "sms_body": sms_body or "",
        }
        if ov.sms_metrics_error:
            packet["sms_metrics_error"] = ov.sms_metrics_error
        for root in _work_log_roots():
            _write_how_to_use(root)
            rel = Path("Runs") / _safe_name(ov.bot) / date / time_key
            dest = root / rel
            if dest.exists():
                rel = Path("Runs") / _safe_name(ov.bot) / date / f"{time_key}__{_safe_name(machine)}"
                dest = root / rel
            _write_run_packet(dest, packet)
            _update_index(root, packet, folder=str(rel).replace("/", "\\"))
            _rebuild_summary_txt(root)
        _write_sms_sidecar(ov, stamp, run_id, sms_body)
    except Exception:
        return


def prepare_sms(
    bot: str,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    **kwargs: Any,
) -> tuple[str, Overview]:
    ov = build_overview(bot, results, elapsed_seconds, worker_count, **kwargs)
    if not ov.run_folder:
        latest = _latest_run_folder(ov.bot)
        if latest is not None:
            ov.run_folder = str(latest)
            if not ov.complete_csv:
                ov.complete_csv = _complete_csv_in(latest)
    return format_sms(ov), ov


def deliver_and_log(
    bot: str,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    send_fn,
    **kwargs: Any,
) -> list[str]:
    """Build SMS, send, then always append the Work Log. Re-raises send errors."""
    extra_footer = kwargs.pop("extra_footer", None)
    body, ov = prepare_sms(bot, results, elapsed_seconds, worker_count, **kwargs)
    if extra_footer:
        footer = str(extra_footer).strip()
        if footer:
            body = f"{body.rstrip()}\n{footer}"
    sms_sent = False
    sids: list[str] = []
    try:
        sids = list(send_fn(body) or [])
        sms_sent = bool(sids)
        return sids
    finally:
        record_work_log(ov, sms_sent=sms_sent, sms_body=body)


def _stamp_date_time(stamp: str, now: datetime) -> tuple[str, str]:
    text = (stamp or "").strip()
    if len(text) >= 15 and text[8] == "_" and text[:8].isdigit() and text[9:15].isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}", text[9:15]
    return now.strftime("%Y-%m-%d"), now.strftime("%H%M%S")


def _write_text(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _write_how_to_use(root: Path) -> None:
    path = root / "How to use.txt"
    try:
        if path.is_file() and "Runs\\" in path.read_text(encoding="utf-8", errors="ignore"):
            return
    except OSError:
        pass
    _write_text(path, _HOW_TO_USE)


def _write_run_packet(dest: Path, packet: dict[str, Any]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    _write_text(dest / "Overview.txt", str(packet.get("sms_body") or ""))
    pointers = [
        f"Bot: {packet.get('bot')}",
        f"Run ID: {packet.get('run_id')}",
        f"Finished: {packet.get('finished_at')}",
        f"Machine: {packet.get('machine')}",
        f"SMS sent: {'yes' if packet.get('sms_sent') else 'no'}",
        f"COMPLETE CSV: {packet.get('complete_csv') or '(none)'}",
        f"Results folder: {packet.get('results_folder') or '(none)'}",
    ]
    _write_text(dest / "Pointers.txt", "\n".join(pointers) + "\n")
    _write_text(dest / "Run.json", json.dumps(packet, indent=2) + "\n")
    with (dest / "Metrics.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["metric", "count", "amount"])
        writer.writeheader()
        for row in packet.get("metrics") or []:
            amount = row.get("amount")
            writer.writerow(
                {
                    "metric": row.get("metric"),
                    "count": row.get("count"),
                    "amount": "" if amount is None else f"{amount:.2f}",
                }
            )


def _load_index(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("runs"), list):
            return data
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return {"runs": []}


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _update_index(root: Path, packet: dict[str, Any], *, folder: str) -> None:
    path = root / "System" / "index.json"
    data = _load_index(path)
    entry = {
        "run_id": packet["run_id"],
        "date": packet["date"],
        "time": packet["time"],
        "bot": packet["bot"],
        "folder": folder,
        "workers": packet["workers"],
        "elapsed": packet["elapsed"],
        "rows_total": packet["rows_total"],
        "rows_success": packet["rows_success"],
        "top_issue": packet["top_issue"],
        "top_issue_count": packet["top_issue_count"],
        "amount_went_through": packet["amount_went_through"],
        "sms_sent": packet["sms_sent"],
    }
    runs = [row for row in data.get("runs") or [] if row.get("run_id") != packet["run_id"]]
    data["updated"] = packet["finished_at"]
    data["runs"] = [entry, *runs]
    _save_json(path, data)


def _rebuild_summary_txt(root: Path) -> None:
    data = _load_index(root / "System" / "index.json")
    runs = list(data.get("runs") or [])
    by_bot: dict[str, list[dict[str, Any]]] = {}
    for row in runs:
        bot = str(row.get("bot") or "Unknown")
        by_bot.setdefault(bot, []).append(row)
    lines = [
        "COMMAND CENTER WORK LOG",
        "=======================",
        "",
        "Grouped by bot. Newest run first. Open the folder under Runs\\ for that run.",
        "See How to use.txt.",
        "",
    ]
    for bot in sorted(by_bot):
        lines.append(f"=== {bot} ===")
        for row in by_bot[bot]:
            clock = str(row.get("time") or "")
            if len(clock) == 6 and clock.isdigit():
                clock = f"{clock[:2]}:{clock[2:4]}:{clock[4:]}"
            bits = [
                str(row.get("date") or ""),
                clock,
                f"{row.get('workers')}w",
                str(row.get("elapsed") or ""),
                f"{row.get('rows_success')}/{row.get('rows_total')}",
            ]
            went = row.get("amount_went_through")
            try:
                if went not in (None, "", 0, 0.0):
                    bits.append(_money(float(went)))
            except (TypeError, ValueError):
                pass
            issue = str(row.get("top_issue") or "").strip()
            if issue:
                bits.append(f"{issue} ({row.get('top_issue_count')})")
            lines.append("  " + "  ".join(str(b) for b in bits if b not in ("", "None")))
            folder = str(row.get("folder") or "")
            if folder:
                lines.append(f"    {folder}")
        lines.append("")
    _write_text(root / "Summary.txt", "\n".join(lines).rstrip() + "\n")


def _latest_run_folder(bot: str) -> Path | None:
    found: list[Path] = []
    roots = [hub_root() / "Results"]
    if _HUB_PROJECT.is_dir():
        roots.append(_HUB_PROJECT / "Results")
    for root in roots:
        folder = root / _safe_name(bot)
        if not folder.is_dir():
            continue
        try:
            dirs = [p for p in folder.iterdir() if p.is_dir()]
        except OSError:
            continue
        if dirs:
            found.append(max(dirs, key=lambda p: p.name))
    if not found:
        return None
    return max(found, key=lambda p: p.name)


def _complete_csv_in(folder: Path) -> str:
    try:
        matches = sorted(folder.glob("*COMPLETE*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return ""
    return str(matches[0]) if matches else ""


def _write_sms_sidecar(ov: Overview, stamp: str, run_id: str, sms_body: str) -> None:
    dests: list[Path] = []
    if ov.run_folder:
        dests.append(Path(ov.run_folder))
    else:
        latest = _latest_run_folder(ov.bot)
        if latest is not None:
            dests.append(latest)
    extra = _HUB_PROJECT / "Results" / _safe_name(ov.bot) / stamp
    try:
        if extra.is_dir() and all(extra.resolve() != d.resolve() for d in dests):
            dests.append(extra)
    except OSError:
        pass
    for dest in dests:
        if not dest.is_dir():
            continue
        try:
            (dest / "sms.txt").write_text(sms_body or "", encoding="utf-8")
            (dest / "run_id.txt").write_text(run_id, encoding="utf-8")
        except OSError:
            continue


def _overview_upload(results: list[dict], elapsed: float, workers: int) -> Overview:
    uploaded = _count_status(results, "success")
    buckets = _bucket_messages(results, UPLOAD_MSG_RULES)
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "uploaded", uploaded)
    for label in (
        "recording no longer exists",
        "missing link",
        "upload form failed",
        "upload failed",
        "error",
    ):
        _add_metric(metrics, label, buckets.get(label, 0))
    return Overview(
        bot="PrivateCompany2 Upload Bot New",
        title="Upload Recording Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=uploaded,
        rows_error=buckets.get("error", 0),
        metrics=metrics,
    )


def _overview_auth(results: list[dict], elapsed: float, workers: int) -> Overview:
    processed = _count_status(results, "processed")
    declined = _count_status(results, "declined")
    skipped = _count_status(results, "skipped")
    duplicate = _count_status(results, "duplicate")
    auth_error = _count_status(results, "auth_error")
    error = _count_status(results, "error")
    went = _sum_amount_for(results, {"processed"})
    declined_amt = _sum_amount_for(results, {"declined"})
    file_amt = _file_amount(results)
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "processed", processed, _metric_amount(processed, went))
    _add_metric(
        metrics,
        "declined",
        declined,
        _metric_amount(declined, declined_amt),
    )
    recent_n, recent_amt = _count_and_sum_for_codes(
        results, {"skipped"}, AUTH_RECENT_OR_TODAY
    )
    if recent_n:
        metrics.append(("_nl", 0, None))
        _add_metric(
            metrics,
            "skipped (recent/already paid)",
            recent_n,
            _metric_amount(recent_n, recent_amt),
        )
        metrics.append(("_nl", 0, None))

    skip_named = recent_n
    for code, (count, amt) in _reason_count_sum_for(results, {"skipped"}).items():
        if code in AUTH_RECENT_OR_TODAY:
            continue
        label = AUTH_REASON_LABELS.get(code, code.replace("_", " ").lower())
        _add_metric(
            metrics,
            f"skipped ({label})",
            count,
            _metric_amount(count, amt),
        )
        skip_named += count
    leftover_skip = max(0, skipped - skip_named)
    if leftover_skip:
        leftover_amt = _sum_amount_for(results, {"skipped"}) - recent_amt - sum(
            amt
            for code, (count, amt) in _reason_count_sum_for(results, {"skipped"}).items()
            if code not in AUTH_RECENT_OR_TODAY
        )
        _add_metric(
            metrics,
            "skipped",
            leftover_skip,
            _metric_amount(leftover_skip, round(leftover_amt, 2)),
        )

    dup_named = 0
    for code, (count, amt) in _reason_count_sum_for(results, {"duplicate"}).items():
        label = AUTH_REASON_LABELS.get(code, code.replace("_", " ").lower())
        _add_metric(
            metrics,
            f"duplicate ({label})",
            count,
            _metric_amount(count, amt),
        )
        dup_named += count
    if not dup_named and duplicate:
        dup_amt = _sum_amount_for(results, {"duplicate"})
        _add_metric(metrics, "duplicate", duplicate, _metric_amount(duplicate, dup_amt))

    auth_named = 0
    for code, (count, amt) in _reason_count_sum_for(results, {"auth_error"}).items():
        label = AUTH_REASON_LABELS.get(code, code.replace("_", " ").lower())
        _add_metric(
            metrics,
            f"auth failed ({label})",
            count,
            _metric_amount(count, amt),
        )
        auth_named += count
    if not auth_named and auth_error:
        auth_amt = _sum_amount_for(results, {"auth_error"})
        _add_metric(
            metrics,
            "auth failed",
            auth_error,
            _metric_amount(auth_error, auth_amt),
        )

    error_named = 0
    for code, (count, amt) in _reason_count_sum_for(results, {"error"}).items():
        label = AUTH_REASON_LABELS.get(code, code.replace("_", " ").lower())
        _add_metric(
            metrics,
            f"error ({label})",
            count,
            _metric_amount(count, amt),
        )
        error_named += count
    leftover_error = max(0, error - error_named) if error_named else error
    if leftover_error:
        err_amt = _sum_amount_for(results, {"error"}) - sum(
            amt
            for _code, (_count, amt) in _reason_count_sum_for(results, {"error"}).items()
        )
        _add_metric(
            metrics,
            "error",
            leftover_error,
            _metric_amount(leftover_error, round(err_amt, 2)),
        )
    return Overview(
        bot="Auth Cron",
        title="Auth Cron Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=processed,
        rows_error=error,
        metrics=metrics,
        amount_file=file_amt,
        amount_went_through=went,
    )


def _overview_auth_inhouse(results: list[dict], elapsed: float, workers: int) -> Overview:
    """Inhouse Auth run: same full Auth report, heading says Auth Inhouse Cron."""
    ov = _overview_auth(results, elapsed, workers)
    ov.bot = "Auth Inhouse Cron"
    ov.title = "Auth Inhouse Cron Complete"
    return ov


def _collection_error_label(message: str) -> str:
    text = (message or "").strip()
    lower = text.lower()
    if "bank transfer" in lower and "not taken" in lower:
        return "bank transfer not taken"
    if "timed out" in lower or "timeout" in lower:
        return "timed out"
    if "browser error" in lower or "webdriver" in lower:
        return "browser"
    if "take payment" in lower or "unavailable" in lower:
        return "take payment unavailable"
    if not text:
        return "unknown"
    # Short readable fallback from the message itself
    compact = " ".join(text.replace("\n", " ").split())
    return compact[:48].rstrip(" .,-")


def _overview_collection(results: list[dict], elapsed: float, workers: int) -> Overview:
    captured_rows = [row for row in results if _row_status(row) == "success"]
    zero = sum(1 for row in captured_rows if parse_amount(row.get("amount")) == 0)
    paid = [row for row in captured_rows if parse_amount(row.get("amount")) > 0]
    captured_amt = round(sum(parse_amount(row.get("amount")) for row in paid), 2)
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "captured", len(paid), captured_amt if paid else None)
    _add_metric(metrics, "zero-pays collected", zero)
    for status, label in (
        ("already_paid", "already paid"),
        ("already_attempted", "already attempted"),
        ("declined", "declined"),
        ("expired_card", "expired"),
        ("insufficient_funds", "insufficient"),
        ("escalation_account", "escalation"),
    ):
        count = _count_status(results, status)
        amt = _sum_amount_for(results, {status})
        _add_metric(metrics, label, count, _metric_amount(count, amt))

    error_buckets: dict[str, tuple[int, float]] = {}
    for row in results:
        if _row_status(row) != "error":
            continue
        label = _collection_error_label(_row_message(row))
        count, amt = error_buckets.get(label, (0, 0.0))
        error_buckets[label] = (count + 1, round(amt + parse_amount(row.get("amount")), 2))
    for label, (count, amt) in sorted(error_buckets.items(), key=lambda item: (-item[1][0], item[0])):
        _add_metric(
            metrics,
            f"error ({label})",
            count,
            _metric_amount(count, amt),
        )

    return Overview(
        bot="PrivateCompany2 Collection Cron",
        title="Collection Cron Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=len(captured_rows),
        rows_error=_count_status(results, "error"),
        metrics=metrics,
        amount_file=_file_amount(results),
        amount_went_through=captured_amt,
        zero_pays=zero,
    )


def _overview_apply(results: list[dict], elapsed: float, workers: int) -> Overview:
    posted = _count_status(results, "success")
    already = _count_status(results, "already_applied")
    posted_amt = _sum_amount_for(results, {"success"})
    already_amt = _sum_amount_for(results, {"already_applied"})
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "new posted", posted, posted_amt if posted else None)
    _add_metric(metrics, "already processed", already, already_amt if already else None)
    _add_metric(metrics, "failures", _count_status(results, "failure"))
    _add_metric(metrics, "error", _count_status(results, "error"))
    return Overview(
        bot="Apply to PrivateCompany1",
        title="Apply to PrivateCompany1 Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=posted,
        rows_error=_count_status(results, "error"),
        metrics=metrics,
        amount_file=_file_amount(results),
        amount_went_through=posted_amt,
    )


def _overview_loan_mod(results: list[dict], elapsed: float, workers: int) -> Overview:
    applied = _count_status(results, "success")
    applied_amt = _sum_amount_for(results, {"success"})
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "applied", applied, applied_amt if applied else None)
    _add_metric(metrics, "already applied", _count_status(results, "already_applied"))
    _add_metric(metrics, "no first payment", _count_status(results, "no_first_payment"))
    _add_metric(metrics, "escalation", _count_status(results, "escalation_account"))
    _add_metric(metrics, "error", _count_status(results, "error"))
    return Overview(
        bot="PrivateCompany2 Loan Mod",
        title="PrivateCompany2 Loan Mod Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=applied,
        rows_error=_count_status(results, "error"),
        metrics=metrics,
        amount_file=_file_amount(results),
        amount_went_through=applied_amt,
    )


def _status_generic(
    bot: str,
    title: str,
    results: list[dict],
    elapsed: float,
    workers: int,
    success_key: str,
    pairs: list[tuple[str, str]],
) -> Overview:
    metrics: list[tuple[str, int, float | None]] = []
    success = 0
    error = 0
    for status, label in pairs:
        count = _count_status(results, status)
        _add_metric(metrics, label, count)
        if status == success_key:
            success = count
        if status == "error" or label == "error":
            error = count
    return Overview(
        bot=bot,
        title=title,
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=success,
        rows_error=error,
        metrics=metrics,
    )


def _overview_privatecompany3(results: list[dict], elapsed: float, workers: int) -> Overview:
    ov = _status_generic(
        "PrivateCompany3 Policy Conversion",
        "PrivateCompany3 Conversion Complete",
        results,
        elapsed,
        workers,
        "success",
        [
            ("success", "completed"),
            ("completed", "completed"),
            ("failure", "failures"),
            ("skipped", "skipped"),
            ("error", "error"),
            ("errors", "error"),
        ],
    )
    metal = _count_status(results, "metal plans", "metal_plans")
    if metal:
        ov.metrics.insert(min(1, len(ov.metrics)), ("metal plans", metal, None))
    ov.rows_success = _count_status(results, "success", "completed")
    ov.rows_error = _count_status(results, "error") + _count_status(results, "errors")
    return ov


def _overview_newsale(results: list[dict], elapsed: float, workers: int) -> Overview:
    return _status_generic(
        "PrivateCompany1 New Sale Conversions",
        "New Sale Conversions Complete",
        results,
        elapsed,
        workers,
        "converted",
        [
            ("converted", "converted"),
            ("no_card", "no card"),
            ("failed", "failed"),
            ("error", "error"),
        ],
    )


def _overview_disable(results: list[dict], elapsed: float, workers: int) -> Overview:
    return _status_generic(
        "PrivateCompany2 Disable Autopay",
        "Disable Autopay Complete",
        results,
        elapsed,
        workers,
        "success",
        [("success", "disabled"), ("skipped", "already off"), ("error", "error")],
    )


def _overview_bih(results: list[dict], elapsed: float, workers: int) -> Overview:
    return _status_generic(
        "PrivateCompany1 Bring Inhouse",
        "Bring Inhouse Complete",
        results,
        elapsed,
        workers,
        "success",
        [("success", "completed"), ("failure", "failures"), ("error", "error")],
    )


def _overview_cancel(results: list[dict], elapsed: float, workers: int) -> Overview:
    metrics: list[tuple[str, int, float | None]] = []
    for status, label in (
        ("success", "completed"),
        ("failure", "failures"),
        ("error", "error"),
    ):
        count = _count_status(results, status)
        amt = _sum_amount_for(results, {status})
        _add_metric(metrics, label, count, _metric_amount(count, amt))
    completed = _count_status(results, "success")
    return Overview(
        bot="PrivateCompany1 Cancellation Cron",
        title="Cancellation Cron Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=completed,
        rows_error=_count_status(results, "error"),
        metrics=metrics,
        amount_file=_file_amount(results),
        amount_went_through=_sum_amount_for(results, {"success"}),
    )


def _overview_clark(results: list[dict], elapsed: float, workers: int) -> Overview:
    metrics: list[tuple[str, int, float | None]] = []
    sms_metrics_error = ""
    try:
        from command_center.ck_sms_metrics import summarize_ck_sms_metrics

        for label, count in summarize_ck_sms_metrics(results):
            _add_metric(metrics, label, count)
    except Exception as exc:
        sms_metrics_error = f"{type(exc).__name__}: {exc}"
        logger.warning(
            "Clark Kent SMS metrics unavailable (%s) — step counts omitted",
            sms_metrics_error,
        )

    partial = _count_status(results, "partial")
    skipped = _count_status(results, "failure", "skipped")
    error = _count_status(results, "error")
    _add_metric(metrics, "partial", partial)
    _add_metric(metrics, "skipped", skipped)
    _add_metric(metrics, "error", error)
    sms_lines: list[str] = []
    if sms_metrics_error:
        sms_lines.append(f"⚠ SMS step counts unavailable ({sms_metrics_error})")
    if partial > 0:
        sms_lines.append(
            f"⚠ {partial} partial — check COMPLETE CSV ErrorMessage"
        )
    return Overview(
        bot="Remove Processed Payments Bot",
        title="Clark Kent Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=_count_status(results, "success"),
        rows_error=error + partial,
        metrics=metrics,
        sms_lines=sms_lines,
        sms_metrics_error=sms_metrics_error,
    )


def _overview_unprocessed(results: list[dict], elapsed: float, workers: int) -> Overview:
    return _status_generic(
        "Remove Unprocessed Payments",
        "Remove Unprocessed Complete",
        results,
        elapsed,
        workers,
        "success",
        [("success", "removed"), ("failure", "skipped"), ("error", "error")],
    )


def _sum_int_field(results: list[dict], key: str) -> int:
    total = 0
    for row in results:
        try:
            total += int(str(row.get(key) or "0"))
        except ValueError:
            continue
    return total


def _overview_remove_papercheck(results: list[dict], elapsed: float, workers: int) -> Overview:
    service_account_removed = _sum_int_field(results, "deleted_count")
    human_pc_kept = _sum_int_field(results, "other_creator_count")
    error = _count_status(results, "error")
    failure = _count_status(results, "failure")
    success = _count_status(results, "success")
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "Service Account PC removed", service_account_removed)
    _add_metric(metrics, "human PC kept", human_pc_kept)
    _add_metric(metrics, "quotes OK", success)
    if failure:
        _add_metric(metrics, "skipped", failure)
    _add_metric(metrics, "error", error)
    return Overview(
        bot="Remove PaperCheck Bot",
        title="Remove PaperCheck Bot Finished",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=success,
        rows_error=error,
        metrics=metrics,
    )


def _overview_crmpc2(results: list[dict], elapsed: float, workers: int) -> Overview:
    matched = sum(1 for row in results if row.get("payment_match"))
    no_match = sum(
        1
        for row in results
        if not row.get("payment_match") and _row_status(row) == "success"
    )
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "matched", matched)
    _add_metric(metrics, "no match", no_match)
    _add_metric(metrics, "error", _count_status(results, "error"))
    return Overview(
        bot="CRMPC2 Payment Source Match",
        title="CRMPC2 Match Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=matched + no_match,
        rows_error=_count_status(results, "error"),
        metrics=metrics,
    )


def _overview_apply_pay(results: list[dict], elapsed: float, workers: int) -> Overview:
    completed = _count_status(results, "completed")
    bad = _count_status(results, "bad address")
    ineligible = _count_status(results, "ineligible updates")
    skipped = _count_status(results, "skipped")
    error = max(0, len(results) - completed - bad - ineligible - skipped)
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "completed", completed)
    _add_metric(metrics, "bad address", bad)
    _add_metric(metrics, "ineligible", ineligible)
    _add_metric(metrics, "skipped", skipped)
    _add_metric(metrics, "error", error)
    return Overview(
        bot="PrivateCompany1 Apply Pay Source_",
        title="Apply Pay Source Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=completed,
        rows_error=error,
        metrics=metrics,
    )


def _is_vin_exists(row: dict) -> bool:
    blob = " ".join(
        [
            _row_status(row),
            _row_message(row),
            str(row.get("error_type") or ""),
            str(row.get("error") or ""),
        ]
    ).lower()
    return (
        "vin exist" in blob
        or "vin already" in blob
        or _row_status(row) in {"vin exists", "vin_exists"}
    )


def _overview_newconv(results: list[dict], elapsed: float, workers: int) -> Overview:
    vin = sum(1 for row in results if _is_vin_exists(row))
    ov = _status_generic(
        "NEW CONVERSION BOT",
        "NEW CONVERSION Complete",
        results,
        elapsed,
        workers,
        "success",
        [("success", "converted"), ("failed", "failed"), ("error", "error")],
    )
    _add_metric(ov.metrics, "VIN exists", vin)
    return ov


def _overview_generic(results: list[dict], elapsed: float, workers: int) -> Overview:
    success = _count_status(results, "success", "processed", "completed", "converted")
    error = _count_status(results, "error")
    metrics: list[tuple[str, int, float | None]] = []
    _add_metric(metrics, "success", success)
    _add_metric(metrics, "error", error)
    return Overview(
        bot="Bot",
        title="Bot Complete",
        workers=workers,
        elapsed_sec=elapsed,
        rows_total=len(results),
        rows_success=success,
        rows_error=error,
        metrics=metrics,
    )
