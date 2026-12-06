"""Email notifications with CSV attachment for Auth Cron run completion."""

from __future__ import annotations

import smtplib
import sys
from configparser import ConfigParser
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

from auth_core import resolve_config_path

_BOT_ROOT = Path(__file__).resolve().parents[1]
_HUB = _BOT_ROOT.parent.parent
if str(_HUB) not in sys.path:
    sys.path.insert(0, str(_HUB))

from command_center.email_report import deliver_run_email  # noqa: E402

BOT_NAME = "Auth Cron"
INHOUSE_BOT_NAME = "Auth Inhouse Cron"


def email_label(name: str | Path | None) -> str:
    """'Auth Inhouse Cron' when the input CSV name starts with it, else 'Auth Cron'."""
    stem = Path(str(name or "")).name
    if stem.lower().startswith(INHOUSE_BOT_NAME.lower()):
        return INHOUSE_BOT_NAME
    return BOT_NAME

def _parse_email_list(raw: str) -> list[str]:
    emails: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        part = part.strip()
        if part and part not in emails:
            emails.append(part)
    return emails


def load_email_settings(config_path: Path | None = None) -> dict:
    config_file = resolve_config_path(config_path)
    parser = ConfigParser()
    parser.read(config_file, encoding="utf-8")
    if not parser.has_section("email"):
        return {"enabled": False}
    return {
        "enabled": parser.getboolean("email", "enabled", fallback=False),
        "smtp_host": parser.get("email", "smtp_host", fallback="").strip(),
        "smtp_port": parser.getint("email", "smtp_port", fallback=587),
        "smtp_user": parser.get("email", "smtp_user", fallback="").strip(),
        "smtp_password": parser.get("email", "smtp_password", fallback="").strip(),
        "from_email": parser.get("email", "from_email", fallback="").strip(),
        "to_emails": _parse_email_list(parser.get("email", "to_emails", fallback="")),
        "use_tls": parser.getboolean("email", "use_tls", fallback=True),
    }


def is_email_configured(settings: dict | None = None, config_path: Path | None = None) -> bool:
    settings = settings or load_email_settings(config_path)
    if not settings.get("enabled"):
        return False
    required = ("smtp_host", "smtp_user", "smtp_password", "from_email")
    return all(settings.get(key) for key in required) and bool(settings.get("to_emails"))


def send_results_email(
    csv_path: Path,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    config_path: Path | None = None,
    *,
    extra_recipients: str | list[str] | None = None,
) -> dict[str, Any]:
    settings = load_email_settings(config_path)
    if not settings.get("enabled"):
        raise ValueError("Email delivery is disabled in config (email enabled = false).")
    if not is_email_configured(settings):
        raise ValueError(
            "Email is not fully configured. Set smtp_host, smtp_user, smtp_password, "
            "from_email, and to_emails in the [email] section."
        )
    return deliver_run_email(
        settings,
        email_label(Path(csv_path).name),
        csv_path,
        results,
        elapsed_seconds,
        worker_count,
        extra_recipients=extra_recipients,
    )

