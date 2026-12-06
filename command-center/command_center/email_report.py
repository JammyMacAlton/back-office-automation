"""HTML + plain run report emails (QoL-N4). Built on sms_summary Overview metrics."""

from __future__ import annotations

import json
import smtplib
from configparser import ConfigParser
from datetime import date, datetime
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path
from typing import Any

try:
    from sms_summary import Overview, _money, _safe_name, build_overview
except ImportError:
    from command_center.sms_summary import (  # type: ignore[no-redef]
        Overview,
        _money,
        _safe_name,
        build_overview,
    )

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

_CC_FONT = '-apple-system,"Segoe UI","Helvetica Neue",Arial,sans-serif'
_CC_MONO = 'ui-monospace,"SF Mono","Cascadia Mono",Consolas,"Roboto Mono",monospace'

_MAX_EMAIL_RECIPIENTS = 20


def _is_valid_email(addr: str) -> bool:
    text = (addr or "").strip()
    if not text or "@" not in text:
        return False
    local, _, domain = text.partition("@")
    return bool(local.strip()) and bool(domain.strip()) and "." in domain


def parse_email_recipients(
    raw: str | list[str] | None,
) -> tuple[list[str], list[str]]:
    """Return (valid addresses, invalid tokens)."""
    if not raw:
        return [], []
    if isinstance(raw, list):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        parts = []
        for chunk in str(raw).replace("\n", ",").replace(";", ",").split(","):
            part = chunk.strip()
            if part:
                parts.append(part)
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for part in parts:
        key = part.lower()
        if key in seen:
            continue
        seen.add(key)
        if _is_valid_email(part):
            valid.append(part)
        else:
            invalid.append(part)
    return valid, invalid


def merge_recipients(
    config_list: list[str],
    extra: str | list[str] | None,
) -> tuple[list[str], int, list[str]]:
    """Merge config to_emails with per-run extras. Returns (merged, extra_added_count, invalid)."""
    merged: list[str] = []
    seen: set[str] = set()
    for addr in config_list or []:
        text = str(addr).strip()
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        merged.append(text)

    extra_valid, invalid = parse_email_recipients(extra)
    extra_added = 0
    for addr in extra_valid:
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        merged.append(addr)
        extra_added += 1

    if len(merged) > _MAX_EMAIL_RECIPIENTS:
        merged = merged[:_MAX_EMAIL_RECIPIENTS]
    return merged, extra_added, invalid


def format_email_sent_log(sent: str | dict[str, Any]) -> str:
    if isinstance(sent, dict):
        total = int(sent.get("recipient_count") or 1)
        extra = int(sent.get("extra_count") or 0)
        attached = sent.get("attached")
        suffix = ""
        if attached is False:
            suffix = " (CSV not attached — too large)"
        elif attached is True:
            suffix = " (CSV attached)"
        head = f"Results email sent to {total} recipient(s)"
        if extra:
            head += f" ({extra} extra)"
        # Envelope detail (Clark Kent Findings email, 2026-10-22): To + Cc and what the server accepted.
        if "accepted_count" in sent and sent.get("envelope_count") is not None:
            cc_count = int(sent.get("cc_count") or 0)
            env = int(sent.get("envelope_count") or 0)
            acc = int(sent.get("accepted_count") or 0)
            refused = sorted((sent.get("refused") or {}).keys())
            head += f" + Cc {cc_count} - server accepted {acc}/{env}"
            head += f" - REFUSED {', '.join(refused)}" if refused else " - refused none"
            attempts = int(sent.get("attempts") or 1)
            if attempts > 1:
                head += f" - attempt {attempts}"
        return f"{head}{suffix}."
    return f"Results email sent ({sent})."


def emit_email_send_logs(emit, sent: str | dict[str, Any]) -> None:
    if isinstance(sent, dict):
        for bad in sent.get("invalid") or []:
            emit({"type": "log", "message": f"Invalid email skipped: {bad}"})
    emit({"type": "log", "message": format_email_sent_log(sent)})


_EMAIL_CONFIG_NAMES = ("config.ini", "Config.txt", "config.txt")


def _email_section_enabled(path: Path) -> bool:
    """True if this file has an [email] section switched on. Never raises."""
    try:
        parser = ConfigParser(interpolation=None)
        parser.read(path, encoding="utf-8")
        if not parser.has_section("email"):
            return False
        return parser.getboolean("email", "enabled", fallback=False)
    except Exception:  # noqa: BLE001 - a malformed candidate is just not a match
        return False


def resolve_email_config(default_config: Path | str) -> Path:
    """Pick the sibling config that actually carries a usable [email] section.

    Config.txt holds the CRM [login]; config.ini is where the live SMTP block
    lives. hub_bot_paths._CONFIG_NAMES only knows about config.txt/Config.txt,
    so the default resolution can never reach the credentials that work.
    Returns default_config unchanged when nothing better is found.
    """
    default_config = Path(default_config)
    base = default_config.parent
    bot_root = base.parent if base.name == "source" else base

    seen: set[str] = set()
    for folder in (bot_root, bot_root / "source", base):
        for name in _EMAIL_CONFIG_NAMES:
            candidate = folder / name
            try:
                key = str(candidate.resolve()).lower()
            except OSError:
                continue
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file() and _email_section_enabled(candidate):
                return candidate
    return default_config


def load_email_settings(config_path: Path | str) -> dict[str, Any]:
    """Read [email] SMTP settings from a bot config.ini / Config.txt."""
    config_file = Path(config_path)
    parser = ConfigParser(interpolation=None)
    parser.read(config_file, encoding="utf-8")
    if not parser.has_section("email"):
        return {"enabled": False}
    raw_to = parser.get("email", "to_emails", fallback="")
    to_emails, invalid = parse_email_recipients(raw_to)
    return {
        "enabled": parser.getboolean("email", "enabled", fallback=False),
        "smtp_host": parser.get("email", "smtp_host", fallback="").strip(),
        "smtp_port": parser.getint("email", "smtp_port", fallback=587),
        "smtp_user": parser.get("email", "smtp_user", fallback="").strip(),
        "smtp_password": parser.get("email", "smtp_password", fallback="").strip(),
        "from_email": parser.get("email", "from_email", fallback="").strip(),
        "to_emails": to_emails,
        "use_tls": parser.getboolean("email", "use_tls", fallback=True),
        "invalid_to_emails": invalid,
    }


def deliver_custom_email(
    settings: dict[str, Any],
    to: str | list[str],
    subject: str,
    plain: str,
    html: str,
    *,
    attachment_path: Path | str | None = None,
    attachment_name: str | None = None,
) -> dict[str, Any]:
    """Send multipart plain + HTML email; optional single file attachment."""
    merged, _extra, invalid = merge_recipients([], to)
    if not merged:
        raise ValueError("No email recipients.")
    send_settings = {**settings, "to_emails": merged}

    message = MIMEMultipart("mixed")
    message["Subject"] = subject
    message["From"] = send_settings["from_email"]
    message["To"] = ", ".join(merged)

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(plain, "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    message.attach(alt)

    attached = False
    attach_bytes = 0
    attach_label = ""
    if attachment_path:
        ap = Path(attachment_path)
        if ap.is_file():
            attach_bytes = ap.stat().st_size
            attach_label = attachment_name or ap.name
            if attach_bytes <= _MAX_ATTACH_BYTES:
                with ap.open("rb") as handle:
                    part = MIMEApplication(handle.read(), Name=attach_label)
                part["Content-Disposition"] = f'attachment; filename="{attach_label}"'
                message.attach(part)
                attached = True

    with smtplib.SMTP(
        send_settings["smtp_host"],
        send_settings["smtp_port"],
        timeout=_SMTP_TIMEOUT_SEC,
    ) as smtp:
        if send_settings.get("use_tls"):
            smtp.starttls()
        smtp.login(send_settings["smtp_user"], send_settings["smtp_password"])
        smtp.sendmail(send_settings["from_email"], merged, message.as_string())

    return {
        "primary": merged[0],
        "recipient_count": len(merged),
        "invalid": invalid,
        "attached": attached,
        "attachment_name": attach_label,
        "attachment_bytes": attach_bytes,
    }


def write_email_sidecar(run_folder: Path | str | None, text: str) -> bool:
    """Persist email outcome next to sms.txt so failures are not live-feed-only.

    Returns True when the sidecar was written. Both bail-outs used to be silent,
    which is why no email.txt has ever appeared next to a finished run.
    """
    if not run_folder:
        return False
    dest = Path(run_folder)
    if not dest.is_dir():
        return False
    try:
        (dest / "email.txt").write_text((text or "").strip() + "\n", encoding="utf-8")
    except OSError:
        return False
    return True


def sms_footer_for_email(sent: str | dict[str, Any] | None, *, status: str) -> str:
    """One-line SMS footer: Email sent / Email sent (CSV not attached) / Email failed / Email skipped."""
    if status == "skipped":
        return "Email skipped"
    if status == "failed":
        return "Email failed"
    if isinstance(sent, dict) and sent.get("attached") is False:
        return "Email sent (CSV not attached — too large)"
    return "Email sent"


def run_subject(bot_name: str, finished_at: datetime | None = None) -> str:
    when = finished_at or datetime.now()
    stamp = when.strftime("%Y-%m-%d %I:%M %p").replace(" 0", " ")
    title = bot_name.strip()
    if not title.lower().endswith("complete"):
        title = f"{title} Complete"
    return f"{title} — {stamp}"


_SKIP_METRIC_NAMES = frozenset(
    {
        "already paid",
        "already attempted",
        "already processed",
        "already applied",
    }
)


def headline_stats(ov: Overview) -> dict[str, Any]:
    """Autoplan-3 counts: total contracts, success, decline, skipped, succ %, $ collected."""
    declined = sum(count for name, count, _ in ov.metrics if name.lower() == "declined")
    skipped = sum(
        count
        for name, count, _ in ov.metrics
        if "skipped" in name.lower() or name.lower() in _SKIP_METRIC_NAMES
    )
    total = ov.rows_total
    success = ov.rows_success
    collected = float(ov.amount_went_through or 0.0)
    return {
        "total_contracts": total,
        "success": success,
        "decline": declined,
        "skipped": skipped,
        "succ_pct": round(100.0 * success / max(total, 1), 1),
        "collected": collected,
    }


def format_headline_line(stats: dict[str, Any]) -> str:
    return (
        f"{stats['total_contracts']:,} total contracts · "
        f"{stats['success']:,} success · "
        f"{stats['decline']:,} decline · "
        f"{stats['skipped']:,} skipped · "
        f"{stats['succ_pct']}% succ · "
        f"{_money(stats['collected'])} collected"
    )


def _auth_skip_display_label(metric_name: str) -> str:
    raw = (metric_name or "").strip()
    lower = raw.lower()
    if lower == "skipped":
        return "Skipped"
    if lower.startswith("skipped ("):
        inner = raw[len("skipped (") :]
        if inner.endswith(")"):
            inner = inner[:-1]
        inner = inner.strip()
        if not inner:
            return "Skipped"
        return inner[:1].upper() + inner[1:]
    if lower.startswith("skipped "):
        rest = raw[8:].strip()
        return rest[:1].upper() + rest[1:] if rest else "Skipped"
    return raw[:1].upper() + raw[1:] if raw else "Skipped"


def skip_reason_parts(ov: Overview) -> list[tuple[str, int]]:
    """Non-zero skip buckets that explain the Skipped KPI (Collection + Auth)."""
    bot = (ov.bot or "").strip()
    parts: list[tuple[str, int]] = []
    if bot == "PrivateCompany2 Collection Cron":
        wanted = {
            "already paid": "Already paid",
            "already attempted": "Already attempted",
        }
        for name, count, _amount in ov.metrics:
            key = (name or "").strip().lower()
            if key in wanted and count > 0:
                parts.append((wanted[key], int(count)))
        return parts
    if bot in ("Auth Cron", "Auth Inhouse Cron"):
        for name, count, _amount in ov.metrics:
            if name == "_nl" or count <= 0:
                continue
            if "skipped" not in (name or "").lower():
                continue
            parts.append((_auth_skip_display_label(name), int(count)))
        return parts
    return []


def format_skip_reasons_line(parts: list[tuple[str, int]]) -> str:
    if not parts:
        return ""
    body = " · ".join(f"{label} {count:,}" for label, count in parts)
    return f"Skipped reasons: {body}"


def _status_snake(label: str) -> str:
    text = (label or "").strip().lower()
    for ch in ("/", "-", " ", "(", ")"):
        text = text.replace(ch, "_")
    while "__" in text:
        text = text.replace("__", "_")
    return text.strip("_") or "status"


def _metric_amount_map(ov: Overview) -> dict[str, float | None]:
    return {
        (name or "").strip().lower(): amount
        for name, _count, amount in ov.metrics
        if name != "_nl"
    }


def _generic_metric_display(name: str) -> str:
    label = (name or "").strip()
    lower = label.lower()
    if "skipped" in lower:
        display = _status_snake(_auth_skip_display_label(label))
        if display != "skipped" and not display.startswith("skipped"):
            return f"skipped_{display}"
        return display
    if lower.startswith("auth failed"):
        if lower.startswith("auth failed ("):
            inner = label[len("auth failed (") :]
            if inner.endswith(")"):
                inner = inner[:-1]
            return f"auth_failed_{_status_snake(inner)}"
        return "auth_failed_unknown"
    if lower.startswith("error"):
        if lower == "error":
            return "error_unknown"
        if lower.startswith("error ("):
            inner = label[len("error (") :]
            if inner.endswith(")"):
                inner = inner[:-1]
            return f"error_{_status_snake(inner)}"
        return _status_snake(label)
    return _status_snake(label)


def outcome_status_rows(ov: Overview) -> list[tuple[str, int, float | None]]:
    """Status rows for email table (snake_case labels, optional amount)."""
    bot = (ov.bot or "").strip()
    amounts = _metric_amount_map(ov)
    if bot == "PrivateCompany2 Collection Cron":
        order = [
            ("captured", "captured"),
            ("zero-pays collected", "zero_pays_collected"),
            ("already paid", "already_paid"),
            ("already attempted", "already_attempted"),
            ("declined", "declined"),
            ("expired", "expired_card"),
            ("insufficient", "insufficient_funds"),
            ("escalation", "escalation_account"),
        ]
        counts = {
            (name or "").strip().lower(): int(count)
            for name, count, _amount in ov.metrics
            if name != "_nl"
        }
        rows: list[tuple[str, int, float | None]] = [
            (snake, counts.get(key, 0), amounts.get(key)) for key, snake in order
        ]
        for name, count, amount in ov.metrics:
            if name == "_nl" or count <= 0:
                continue
            lower = (name or "").strip().lower()
            if not lower.startswith("error"):
                continue
            rows.append((_generic_metric_display(name), int(count), amount))
        return rows

    if bot in ("Auth Cron", "Auth Inhouse Cron"):
        rows = []
        for name, count, amount in ov.metrics:
            if name == "_nl" or count <= 0:
                continue
            rows.append((_generic_metric_display(name), int(count), amount))
        return rows

    # Every other bot: full Overview metrics (same table style as Auth/Collection).
    rows = []
    for name, count, amount in ov.metrics:
        if name == "_nl" or count <= 0:
            continue
        rows.append((_generic_metric_display(name), int(count), amount))
    return rows


def format_outcome_status_plain(rows: list[tuple[str, int, float | None]]) -> list[str]:
    if not rows:
        return []
    show_amt = any(amt is not None for _label, _count, amt in rows)
    if show_amt:
        lines = ["Loan Status | No of Loans | Amount"]
    else:
        lines = ["Loan Status | No of Loans"]
    total = 0
    total_amt = 0.0
    any_amt = False
    for label, count, amount in rows:
        if show_amt:
            amt_txt = _money(amount) if amount is not None else "—"
            lines.append(f"{label} | {count:,} | {amt_txt}")
            if amount is not None:
                total_amt += float(amount)
                any_amt = True
        else:
            lines.append(f"{label} | {count:,}")
        total += count
    if show_amt:
        grand_amt = _money(total_amt) if any_amt else "—"
        lines.append(f"Grand Total | {total:,} | {grand_amt}")
    else:
        lines.append(f"Grand Total | {total:,}")
    return lines


# Email shell + status table (light grey page — not dark CC chrome)
_EMAIL_PAGE_BG = "transparent"
_EMAIL_HEADER_BG = "#d1d5db"
_EMAIL_HEADER_INK = "#0f172a"
_EMAIL_HEADER_MUTED = "#4b5563"
_EMAIL_CARD_BORDER = "#9ca3af"
_TABLE_NAVY = "#1e3a5f"
_TABLE_LABEL_BG = "#d1d5db"
_TABLE_VALUE_BG = "#ffffff"
_TABLE_INK = "#111827"

# Command Center UI tokens (index.html :root + drawer) — inline for email clients
_CC_BG = _EMAIL_PAGE_BG
_CC_DRAWER = _EMAIL_HEADER_BG
_CC_SURFACE = "#151b23"
_CC_BORDER = _EMAIL_CARD_BORDER
_CC_INK = _EMAIL_HEADER_INK
_CC_MUTED = _EMAIL_HEADER_MUTED
_CC_SECTION = "#6b7280"
_CC_FONT = '-apple-system,"Segoe UI","Helvetica Neue",Arial,sans-serif'
_CC_MONO = 'ui-monospace,"SF Mono","Cascadia Mono",Consolas,"Roboto Mono",monospace'


def _status_count_table_html(
    rows: list[tuple[str, int, float | None]],
    *,
    left_header: str = "Loan Status",
    right_header: str = "No of Loans",
    amount_header: str = "Amount",
) -> str:
    if not rows:
        return ""
    show_amt = any(amt is not None for _label, _count, amt in rows)
    body_rows = []
    total = 0
    total_amt = 0.0
    any_amt = False
    for label, count, amount in rows:
        total += count
        cells = (
            f'<td style="padding:8px 12px;background:{_TABLE_LABEL_BG};color:{_TABLE_INK};'
            f'font-weight:700;font-size:13px;text-align:left;">{escape(label)}</td>'
            f'<td style="padding:8px 12px;background:{_TABLE_VALUE_BG};color:{_TABLE_INK};'
            f'font-weight:700;font-size:13px;text-align:right;'
            f'font-variant-numeric:tabular-nums;">{count:,}</td>'
        )
        if show_amt:
            if amount is not None:
                total_amt += float(amount)
                any_amt = True
                amt_txt = _money(amount)
            else:
                amt_txt = "—"
            cells += (
                f'<td style="padding:8px 12px;background:{_TABLE_VALUE_BG};color:{_TABLE_INK};'
                f'font-weight:700;font-size:13px;text-align:right;'
                f'font-variant-numeric:tabular-nums;">{escape(amt_txt)}</td>'
            )
        body_rows.append(f"<tr>{cells}</tr>")

    header = (
        "<tr>"
        f'<td style="padding:10px 12px;background:{_TABLE_NAVY};color:#ffffff;'
        f'font-weight:700;font-size:13px;text-align:left;">{escape(left_header)}</td>'
        f'<td style="padding:10px 12px;background:{_TABLE_NAVY};color:#ffffff;'
        f'font-weight:700;font-size:13px;text-align:right;">{escape(right_header)}</td>'
    )
    if show_amt:
        header += (
            f'<td style="padding:10px 12px;background:{_TABLE_NAVY};color:#ffffff;'
            f'font-weight:700;font-size:13px;text-align:right;">{escape(amount_header)}</td>'
        )
    header += "</tr>"

    footer = (
        "<tr>"
        f'<td style="padding:10px 12px;background:{_TABLE_NAVY};color:#ffffff;'
        f'font-weight:700;font-size:13px;text-align:left;">Grand Total</td>'
        f'<td style="padding:10px 12px;background:{_TABLE_NAVY};color:#ffffff;'
        f'font-weight:700;font-size:13px;text-align:right;'
        f'font-variant-numeric:tabular-nums;">{total:,}</td>'
    )
    if show_amt:
        grand_amt = _money(total_amt) if any_amt else "—"
        footer += (
            f'<td style="padding:10px 12px;background:{_TABLE_NAVY};color:#ffffff;'
            f'font-weight:700;font-size:13px;text-align:right;'
            f'font-variant-numeric:tabular-nums;">{escape(grand_amt)}</td>'
        )
    footer += "</tr>"

    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="margin-top:14px;border-collapse:collapse;overflow:hidden;'
        f'border-radius:4px;">'
        + header
        + "".join(body_rows)
        + footer
        + "</table>"
    )


def _outcome_status_table_html(ov: Overview) -> str:
    return _status_count_table_html(outcome_status_rows(ov))


def _kpi_card_html(label: str, value: str) -> str:
    return (
        f'<td width="16.66%" style="padding:4px;vertical-align:top;">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="background:#ffffff;border:1px solid {_CC_BORDER};border-radius:9px;">'
        f'<tr><td style="padding:12px 8px;text-align:center;">'
        f'<div style="font-size:10px;font-weight:700;color:{_CC_MUTED};text-transform:uppercase;'
        f'letter-spacing:0.07em;line-height:1.3;">{escape(label)}</div>'
        f'<div style="font-size:20px;font-weight:700;color:#0f172a;margin-top:8px;'
        f'line-height:1.1;font-variant-numeric:tabular-nums;">{escape(value)}</div>'
        f"</td></tr></table></td>"
    )


def _breakdown_row_html(stats: dict[str, Any]) -> str:
    cards = [
        ("Total Contracts", f"{stats['total_contracts']:,}"),
        ("Success", f"{stats['success']:,}"),
        ("Decline", f"{stats['decline']:,}"),
        ("Skipped", f"{stats['skipped']:,}"),
        ("Succ %", f"{stats['succ_pct']}%"),
        ("$ Collected", _money(stats["collected"])),
    ]
    cells = "".join(_kpi_card_html(label, value) for label, value in cards)
    return (
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">'
        f"<tr>{cells}</tr></table>"
    )


_MAX_ATTACH_BYTES = 2 * 1024 * 1024  # 2 MB — skip attach so SMTP cannot stall the summary
_SMTP_TIMEOUT_SEC = 180


def _format_bytes(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def build_plain_report(
    bot_name: str,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    *,
    csv_path: Path | str = "",
    finished_at: datetime | None = None,
    csv_attached: bool = True,
    csv_skip_reason: str = "",
) -> tuple[str, Overview]:
    ov = build_overview(
        bot_name,
        results,
        elapsed_seconds,
        worker_count,
        complete_csv=str(csv_path) if csv_path else "",
    )
    stats = headline_stats(ov)
    lines = [ov.title, format_headline_line(stats)]
    status_rows = outcome_status_rows(ov)
    if status_rows:
        lines.extend(format_outcome_status_plain(status_rows))
    else:
        skip_line = format_skip_reasons_line(skip_reason_parts(ov))
        if skip_line:
            lines.append(skip_line)
    for extra in ov.sms_lines:
        if extra.strip():
            lines.append(extra.strip())
    if csv_path:
        path = Path(csv_path)
        if csv_attached:
            lines.extend(["", f"Full results attached: {path.name}"])
        else:
            size_note = ""
            try:
                size_note = f" ({_format_bytes(path.stat().st_size)})"
            except OSError:
                pass
            lines.extend(
                [
                    "",
                    f"COMPLETE file (not attached): {path.name}{size_note}",
                    f"Location: {path}",
                    csv_skip_reason
                    or "CSV too large to attach — open the file above.",
                ]
            )
    when = finished_at or datetime.now()
    lines.append(f"Finished: {when.strftime('%Y-%m-%d %I:%M:%S %p')}")
    return "\n".join(lines), ov


def build_html_report(
    ov: Overview,
    *,
    csv_name: str = "",
    finished_at: datetime | None = None,
    csv_attached: bool = True,
    csv_skip_note: str = "",
) -> str:
    when = finished_at or datetime.now()
    stats = headline_stats(ov)
    breakdown_html = _breakdown_row_html(stats)
    status_html = _outcome_status_table_html(ov)

    if csv_name and csv_attached:
        attachment = (
            f'<p style="margin:16px 0 0;font-family:{_CC_MONO};font-size:12px;color:{_CC_MUTED};">'
            f"Attachment: <strong style=\"color:{_CC_INK};\">{escape(csv_name)}</strong></p>"
        )
    elif csv_name:
        attachment = (
            f'<p style="margin:16px 0 0;font-family:{_CC_MONO};font-size:12px;color:{_CC_MUTED};">'
            f"COMPLETE (not attached): <strong style=\"color:{_CC_INK};\">{escape(csv_name)}</strong>"
            f"<br>{escape(csv_skip_note or 'CSV too large to attach — open the file on the shared Results folder.')}"
            f"</p>"
        )
    else:
        attachment = ""

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:{_EMAIL_PAGE_BG};font-family:{_CC_FONT};">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:720px;margin:0 auto;background:#ffffff;border-radius:10px;
                border:1px solid {_EMAIL_CARD_BORDER};overflow:hidden;
                box-shadow:0 8px 24px rgba(15,23,42,0.12);">
    <tr><td style="background:{_EMAIL_HEADER_BG};padding:20px 24px;border-bottom:1px solid {_EMAIL_CARD_BORDER};">
      <div style="font-size:1.1rem;font-weight:700;color:{_EMAIL_HEADER_INK};">{escape(ov.title)}</div>
      <div style="font-size:0.78rem;color:{_EMAIL_HEADER_MUTED};margin-top:6px;">
        {escape(when.strftime("%A, %B %d, %Y · %I:%M %p"))}
      </div>
    </td></tr>
    <tr><td style="padding:20px 24px 24px;background:#ffffff;">
      <div style="font-size:11px;font-weight:700;letter-spacing:0.07em;text-transform:uppercase;
                  color:{_CC_SECTION};margin-bottom:10px;">Breakdown</div>
      {breakdown_html}
      {status_html}
      {attachment}
    </td></tr>
  </table>
</body></html>"""


def deliver_run_email(
    settings: dict[str, Any],
    bot_name: str,
    csv_path: Path,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    *,
    finished_at: datetime | None = None,
    extra_recipients: str | list[str] | None = None,
) -> dict[str, Any]:
    """Send multipart plain + HTML report; attach COMPLETE only if under 2 MB."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Results CSV not found: {csv_path}")

    merged, extra_count, invalid = merge_recipients(
        list(settings.get("to_emails") or []),
        extra_recipients,
    )
    if not merged:
        raise ValueError("No email recipients after merging config and per-run extras.")
    send_settings = {**settings, "to_emails": merged}

    csv_size = csv_path.stat().st_size
    attach = csv_size <= _MAX_ATTACH_BYTES
    skip_reason = ""
    if not attach:
        skip_reason = (
            f"CSV too large to attach ({_format_bytes(csv_size)}; "
            f"limit {_format_bytes(_MAX_ATTACH_BYTES)}) — open the file above."
        )

    when = finished_at or datetime.now()
    subject = run_subject(bot_name, when)
    plain, ov = build_plain_report(
        bot_name,
        results,
        elapsed_seconds,
        worker_count,
        csv_path=csv_path,
        finished_at=when,
        csv_attached=attach,
        csv_skip_reason=skip_reason,
    )
    html = build_html_report(
        ov,
        csv_name=csv_path.name,
        finished_at=when,
        csv_attached=attach,
        csv_skip_note=skip_reason or f"Location: {csv_path}",
    )

    message = MIMEMultipart("mixed")
    message["Subject"] = subject
    message["From"] = send_settings["from_email"]
    message["To"] = ", ".join(merged)

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(plain, "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    message.attach(alt)

    if attach:
        try:
            with csv_path.open("rb") as handle:
                attachment = MIMEApplication(handle.read(), Name=csv_path.name)
            attachment["Content-Disposition"] = f'attachment; filename="{csv_path.name}"'
            message.attach(attachment)
        except OSError:
            attach = False
            skip_reason = "Could not read COMPLETE for attach — summary sent without file."

    with smtplib.SMTP(
        send_settings["smtp_host"],
        send_settings["smtp_port"],
        timeout=_SMTP_TIMEOUT_SEC,
    ) as smtp:
        if send_settings.get("use_tls"):
            smtp.starttls()
        smtp.login(send_settings["smtp_user"], send_settings["smtp_password"])
        smtp.sendmail(send_settings["from_email"], merged, message.as_string())

    return {
        "primary": merged[0],
        "recipient_count": len(merged),
        "extra_count": extra_count,
        "invalid": invalid,
        "attached": attach,
        "csv_name": csv_path.name,
        "csv_bytes": csv_size,
        "sms_footer": (
            "Email sent"
            if attach
            else "Email sent (CSV not attached — too large)"
        ),
    }


def _work_log_root() -> Path:
    return hub_root() / "Results" / "Work Log"


def load_runs_in_range(
    bot_name: str,
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """Load Run.json packets for a bot between start and end dates (inclusive)."""
    bot_dir = _work_log_root() / "Runs" / _safe_name(bot_name)
    if not bot_dir.is_dir():
        return []
    runs: list[dict[str, Any]] = []
    for date_dir in sorted(bot_dir.iterdir()):
        if not date_dir.is_dir():
            continue
        try:
            run_date = datetime.strptime(date_dir.name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if run_date < start or run_date > end:
            continue
        for run_folder in date_dir.iterdir():
            if not run_folder.is_dir():
                continue
            json_path = run_folder / "Run.json"
            if not json_path.is_file():
                continue
            try:
                packet = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(packet, dict):
                    runs.append(packet)
            except (OSError, json.JSONDecodeError):
                continue
    return runs


def build_aggregate_html(bot_name: str, runs: list[dict[str, Any]]) -> str:
    """Roll up Work Log runs into a range summary HTML report."""
    if not runs:
        return f"<html><body><p>No runs found for {escape(bot_name)}.</p></body></html>"

    total_rows = sum(int(r.get("rows_total") or 0) for r in runs)
    total_success = sum(int(r.get("rows_success") or 0) for r in runs)
    total_file = round(sum(float(r.get("amount_file") or 0) for r in runs), 2)
    total_went = round(sum(float(r.get("amount_went_through") or 0) for r in runs), 2)
    metric_totals: dict[str, dict[str, float]] = {}

    for run in runs:
        for row in run.get("metrics") or []:
            name = str(row.get("metric") or "")
            if not name or name == "_nl":
                continue
            bucket = metric_totals.setdefault(name, {"count": 0.0, "amount": 0.0})
            bucket["count"] += float(row.get("count") or 0)
            amt = row.get("amount")
            if amt not in (None, ""):
                bucket["amount"] += float(amt)

    fake_metrics = [
        (name, int(data["count"]), data["amount"] if data["amount"] else None)
        for name, data in sorted(metric_totals.items(), key=lambda x: -x[1]["count"])
    ]
    ov = Overview(
        bot=bot_name,
        title=f"{bot_name} Range Report",
        workers=max(int(r.get("workers") or 1) for r in runs),
        elapsed_sec=sum(int(r.get("elapsed_sec") or 0) for r in runs),
        rows_total=total_rows,
        rows_success=total_success,
        rows_error=sum(int(r.get("rows_error") or 0) for r in runs),
        metrics=fake_metrics,
        amount_file=total_file,
        amount_went_through=total_went,
    )
    span = f"{runs[-1].get('date', '?')} → {runs[0].get('date', '?')} ({len(runs)} runs)"
    html = build_html_report(ov, finished_at=datetime.now())
    return html.replace(
        escape(ov.title),
        f"{escape(ov.title)}<br><span style=\"font-size:13px;color:#94a3b8;\">{escape(span)}</span>",
        1,
    )
