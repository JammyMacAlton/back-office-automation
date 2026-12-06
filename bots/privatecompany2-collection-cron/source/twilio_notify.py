"""Twilio SMS notifications for payment run completion."""

from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path

from payment_core import resolve_config_path, summarize_results

DEFAULT_TWILIO_ENV_NAME = ".env"


def _load_dotenv_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _normalize_phone(raw: str) -> str:
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    if raw.strip().startswith("+"):
        return raw.strip()
    return raw.strip()


def _parse_notify_phones(parser: ConfigParser) -> list[str]:
    raw = parser.get("twilio", "notify_phones", fallback="").strip()
    if not raw:
        raw = parser.get("twilio", "notify_phone", fallback="").strip()
    if not raw:
        return []

    phones: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        normalized = _normalize_phone(part)
        if normalized and normalized not in phones:
            phones.append(normalized)
    return phones


def _resolve_env_file(config_file: Path, env_path_raw: str) -> Path:
    """Resolve Twilio .env next to Config.txt (portable-friendly)."""
    raw = (env_path_raw or DEFAULT_TWILIO_ENV_NAME).strip() or DEFAULT_TWILIO_ENV_NAME
    path = Path(raw)
    if not path.is_absolute():
        path = config_file.parent / path
    return path


def load_twilio_settings(config_path: Path | None = None) -> dict[str, str | list[str]]:
    config_file = resolve_config_path(config_path)
    parser = ConfigParser()
    parser.read(config_file, encoding="utf-8")

    env_path = _resolve_env_file(
        config_file,
        parser.get("twilio", "env_file", fallback=""),
    )
    env_values = _load_dotenv_file(env_path)

    return {
        "account_sid": parser.get("twilio", "account_sid", fallback="").strip()
        or env_values.get("TWILIO_ACCOUNT_SID", ""),
        "auth_token": parser.get("twilio", "auth_token", fallback="").strip()
        or env_values.get("TWILIO_AUTH_TOKEN", ""),
        "from_number": parser.get("twilio", "from_number", fallback="").strip()
        or env_values.get("TWILIO_PHONE_NUMBER", ""),
        "notify_phones": _parse_notify_phones(parser),
    }

SMS_BOT_NAME = "PrivateCompany2 Collection Cron"

def build_summary_message(results: list[dict], elapsed_seconds: float, worker_count: int) -> str:
    try:
        from command_center.sms_summary import prepare_sms
        body, _ov = prepare_sms(SMS_BOT_NAME, results, elapsed_seconds, worker_count)
        return body
    except ImportError:
        return (
            f"{SMS_BOT_NAME} Complete\n"
            f"{worker_count}w | {int(elapsed_seconds)}s\n"
            f"{len(results or [])} total"
        )


def send_completion_sms(
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    config_path: Path | None = None,
    *,
    extra_footer: str | None = None,
) -> list[str]:
    def _send(body: str) -> list[str]:
        settings = load_twilio_settings(config_path)
        notify_phones = list(settings.get("notify_phones") or [])
        missing = [
            name
            for name, value in (
                ("account_sid", settings.get("account_sid")),
                ("auth_token", settings.get("auth_token")),
                ("from_number", settings.get("from_number")),
            )
            if not value
        ]
        if missing:
            raise ValueError("Twilio is not fully configured. Set credentials in twilio env_file.")
        if not notify_phones:
            raise ValueError(
                "No notify phones configured. Set notify_phones in config (comma-separated)."
            )
        try:
            from twilio.rest import Client
        except ImportError as exc:
            raise ImportError("Install twilio: pip install twilio") from exc
        client = Client(settings["account_sid"], settings["auth_token"])
        sids: list[str] = []
        for phone in notify_phones:
            message = client.messages.create(
                body=body,
                from_=settings["from_number"],
                to=phone,
            )
            sids.append(message.sid)
        return sids

    try:
        from command_center.sms_summary import deliver_and_log
    except ImportError:
        body = build_summary_message(results, elapsed_seconds, worker_count)
        if extra_footer:
            body = f"{body.rstrip()}\n{str(extra_footer).strip()}"
        return _send(body)
    return deliver_and_log(
        SMS_BOT_NAME,
        results,
        elapsed_seconds,
        worker_count,
        _send,
        extra_footer=extra_footer,
    )

