"""Shared Twilio SMS helpers for Command Center bot adapters."""

from __future__ import annotations

from configparser import ConfigParser
from pathlib import Path
from typing import Callable

from command_center.hub_bot_paths import bot_root_from_source, source_module_dir

DEFAULT_TWILIO_ENV_NAME = ".env"
STANDARD_NOTIFY_PHONES = ""


def _load_dotenv_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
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


def _ini_text_tolerant(raw_text: str) -> str:
    """Drop bare KEY=value lines before the first [section] header."""
    lines_out: list[str] = []
    seen_section = False
    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            seen_section = True
            lines_out.append(line)
            continue
        if not seen_section:
            if stripped and not stripped.startswith("#") and "=" in stripped:
                continue
        lines_out.append(line)
    return "\n".join(lines_out)


def _load_ini_tolerant(path: Path) -> ConfigParser | None:
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    parser = ConfigParser()
    try:
        parser.read_string(_ini_text_tolerant(raw))
    except (UnicodeError, ValueError):
        return None
    return parser


def parse_notify_phone_count(config_path: Path) -> int:
    """Count notify phones in [twilio], tolerating mixed CRM KEY=value + INI configs."""
    parser = _load_ini_tolerant(config_path)
    if parser is None or not parser.has_section("twilio"):
        return 0
    return len(_parse_notify_phones(parser))


def _resolve_env_file(config_file: Path, env_path_raw: str) -> Path:
    raw = (env_path_raw or DEFAULT_TWILIO_ENV_NAME).strip() or DEFAULT_TWILIO_ENV_NAME
    path = Path(raw)
    if not path.is_absolute():
        path = config_file.parent / path
    return path


def _hub_root_env_path() -> Path | None:
    try:
        from command_center.paths import hub_root

        candidate = hub_root() / DEFAULT_TWILIO_ENV_NAME
        return candidate if candidate.is_file() else None
    except Exception:
        return None


def _env_lookup_chain(config_file: Path, env_path_raw: str) -> dict[str, str]:
    """Load Twilio credentials from bot .env, then bot root, then Command Center hub .env."""
    values: dict[str, str] = {}
    candidates: list[Path] = []
    primary = _resolve_env_file(config_file, env_path_raw)
    candidates.append(primary)
    bot_root = config_file.parent
    if bot_root.name == "source":
        bot_root = bot_root.parent
    candidates.append(bot_root / DEFAULT_TWILIO_ENV_NAME)
    candidates.append(config_file.parent / DEFAULT_TWILIO_ENV_NAME)
    hub_env = _hub_root_env_path()
    if hub_env is not None:
        candidates.append(hub_env)

    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        for key, value in _load_dotenv_file(path).items():
            if value and (key not in values or not str(values.get(key, "")).strip()):
                values[key] = value
    return values


def twilio_config_candidates(
    caller_file: str,
    explicit: Path | None = None,
) -> list[Path]:
    """Ordered config files that may contain a [twilio] section."""
    here = source_module_dir(caller_file)
    bot_root = bot_root_from_source(here)
    seen: set[Path] = set()
    out: list[Path] = []

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved not in seen:
            seen.add(resolved)
            out.append(path)

    if explicit is not None:
        add(explicit)
    for base in (bot_root, here):
        for name in ("config.ini", "Config.txt", "config.txt"):
            add(base / name)
    return out


def find_twilio_config(
    caller_file: str,
    explicit: Path | None = None,
) -> Path | None:
    for path in twilio_config_candidates(caller_file, explicit):
        if not path.is_file():
            continue
        parser = _load_ini_tolerant(path)
        if parser is None:
            continue
        if parser.has_section("twilio"):
            return path
    return None


def load_twilio_settings(
    caller_file: str,
    config_path: Path | None = None,
) -> dict[str, str | list[str]]:
    config_file = find_twilio_config(caller_file, config_path)
    if config_file is None:
        raise FileNotFoundError(
            "No [twilio] section found in bot config (Config.txt, config.txt, or config.ini)."
        )
    parser = _load_ini_tolerant(config_file)
    if parser is None or not parser.has_section("twilio"):
        raise FileNotFoundError(
            "No [twilio] section found in bot config (Config.txt, config.txt, or config.ini)."
        )
    env_path = _resolve_env_file(
        config_file,
        parser.get("twilio", "env_file", fallback=""),
    )
    env_values = _env_lookup_chain(
        config_file,
        parser.get("twilio", "env_file", fallback=""),
    )
    return {
        "config_file": str(config_file),
        "account_sid": parser.get("twilio", "account_sid", fallback="").strip()
        or env_values.get("TWILIO_ACCOUNT_SID", ""),
        "auth_token": parser.get("twilio", "auth_token", fallback="").strip()
        or env_values.get("TWILIO_AUTH_TOKEN", ""),
        "from_number": parser.get("twilio", "from_number", fallback="").strip()
        or env_values.get("TWILIO_PHONE_NUMBER", ""),
        "notify_phones": _parse_notify_phones(parser),
    }


def build_summary_message(
    title: str,
    stats: dict[str, int],
    elapsed_seconds: float,
    worker_count: int,
) -> str:
    minutes, seconds = divmod(int(elapsed_seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        elapsed = f"{hours}h {minutes}m {seconds}s"
    elif minutes:
        elapsed = f"{minutes}m {seconds}s"
    else:
        elapsed = f"{seconds}s"

    lines = [
        f"{title} Run Complete",
        f"Workers: {worker_count} | Time: {elapsed}",
        f"Total: {stats.get('total', 0)}",
    ]
    for key in sorted(stats):
        if key == "total":
            continue
        label = key.replace("_", " ").title()
        lines.append(f"{label}: {stats[key]}")
    return "\n".join(lines)


def _send_body(
    body: str,
    *,
    caller_file: str,
    config_path: Path | None = None,
) -> list[str]:
    settings = load_twilio_settings(caller_file, config_path)
    notify_phones = settings["notify_phones"]
    missing = [
        name
        for name, value in (
            ("account_sid", settings["account_sid"]),
            ("auth_token", settings["auth_token"]),
            ("from_number", settings["from_number"]),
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


def _synthetic_rows(stats: dict[str, int]) -> list[dict]:
    rows: list[dict] = []
    skip_keys = {
        "total",
        "applied_amount",
        "skipped_amount",
        "captured_amount",
        "total_amount",
    }
    for key, value in (stats or {}).items():
        if key in skip_keys:
            continue
        try:
            count = int(value or 0)
        except (TypeError, ValueError):
            continue
        status = str(key).strip().lower()
        message = "VIN exists" if "vin" in status else ""
        for _ in range(max(0, count)):
            rows.append({"status": status, "message": message})
    return rows


def send_completion_sms(
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    caller_file: str,
    *,
    title: str = "Bot",
    config_path: Path | None = None,
    stats_fn: Callable[[list[dict]], dict[str, int]] | None = None,
) -> list[str]:
    rows = list(results or [])
    if not rows and stats_fn is not None:
        rows = _synthetic_rows(stats_fn(results))
    def _send(body: str) -> list[str]:
        return _send_body(body, caller_file=caller_file, config_path=config_path)

    try:
        from command_center.sms_summary import deliver_and_log
    except ImportError:
        stats = stats_fn(results) if stats_fn else {"total": len(results or [])}
        return _send(build_summary_message(title, stats, elapsed_seconds, worker_count))
    return deliver_and_log(title, rows, elapsed_seconds, worker_count, _send)


def maybe_send_start_sms(
    job: dict | None = None,
    *,
    title: str,
    input_name: str | None = None,
    rows_total: int | None = None,
    caller_file: str,
    config_path: Path | None = None,
) -> list[str] | None:
    """Send the start SMS unless the job already did, or the Twilio toggle is off.

    ETA lookup is best-effort: a Work Log parse error must not suppress the text.
    Marks job['_start_sms_sent'] so JobManager cannot double-send after an exe rebuild.
    """
    state = job if isinstance(job, dict) else {}
    if state.get("_start_sms_sent"):
        return None
    if not bool(state.get("send_sms", True)):
        return None
    name = (input_name or Path(str(state.get("csv_path") or "")).name).strip()
    eta_seconds = None
    try:
        from command_center.sms_summary import estimate_eta_seconds

        eta_seconds = estimate_eta_seconds(title, rows_total)
    except Exception:
        eta_seconds = None
    try:
        sids = send_start_sms(
            title=title,
            input_name=name,
            eta_seconds=eta_seconds,
            caller_file=caller_file,
            config_path=config_path,
        )
    except Exception:
        # DNS/offline/VPN blocks must not prevent the bot run from starting.
        return None
    state["_start_sms_sent"] = True
    return sids


def send_start_sms(
    *,
    title: str,
    input_name: str,
    eta_seconds: int | None = None,
    caller_file: str,
    config_path: Path | None = None,
) -> list[str]:
    try:
        from command_center.sms_summary import format_start_sms
    except ImportError:
        eta_text = "estimate unavailable" if eta_seconds is None else f"about {int(eta_seconds)}s"
        body = f"{title} STARTED\nFile: {input_name or '(unknown)'}\nETA: {eta_text}"
    else:
        body = format_start_sms(title, input_name, eta_seconds)
    return _send_body(body, caller_file=caller_file, config_path=config_path)
