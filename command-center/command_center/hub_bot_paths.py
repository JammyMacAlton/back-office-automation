"""Path helpers for bot source modules (dev hub + portable Command Center exe)."""

from __future__ import annotations

import sys
from configparser import ConfigParser
from pathlib import Path

_CONFIG_NAMES = ("config.txt", "Config.txt")
_DEFAULT_ENV_NAME = ".env"


def _hub_root() -> Path | None:
    if not getattr(sys, "frozen", False):
        return None
    hub = Path(sys.executable).resolve().parent
    if (hub / "bots.json").is_file():
        return hub
    return None


def source_module_dir(caller_file: str) -> Path:
    return Path(caller_file).resolve().parent


def bot_root_from_source(source_dir: Path) -> Path:
    if source_dir.name == "source" and (source_dir.parent / "bot_manifest.json").is_file():
        return source_dir.parent
    return source_dir


def app_base_dir(caller_file: str) -> Path:
    """Directory for config.csv, results, and template files."""
    here = source_module_dir(caller_file)
    if _hub_root() is not None:
        bot_root = bot_root_from_source(here)
        for base in (bot_root, here):
            for name in _CONFIG_NAMES:
                if (base / name).is_file():
                    return base
        return here
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    bot_root = bot_root_from_source(here)
    for name in _CONFIG_NAMES:
        if (bot_root / name).is_file():
            return bot_root
    return here


def default_config_path(caller_file: str) -> Path:
    base = app_base_dir(caller_file)
    for name in _CONFIG_NAMES:
        path = base / name
        if path.is_file():
            return path
    return base / "config.txt"


def default_privatecompany2_config_path(caller_file: str) -> Path:
    """config.ini with [login] for dual CRM+PrivateCompany2 bots."""
    here = source_module_dir(caller_file)
    bot_root = bot_root_from_source(here)
    for base in (bot_root, here):
        path = base / "config.ini"
        if path.is_file():
            return path
    return bot_root / "config.ini"


def config_search_paths(caller_file: str) -> list[Path]:
    """Ordered config candidates (portable hub, standalone exe, dev source)."""
    here = source_module_dir(caller_file)
    bot_root = bot_root_from_source(here)
    seen: set[Path] = set()
    out: list[Path] = []

    def add(path: Path) -> None:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)

    hub = _hub_root()
    if hub is not None:
        for base in (bot_root, here):
            for name in _CONFIG_NAMES:
                add(base / name)
    elif getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for name in _CONFIG_NAMES:
            add(exe_dir / name)
    for base in (bot_root, here):
        for name in _CONFIG_NAMES:
            add(base / name)
    return out


def _parse_crm_kv_file(path: Path) -> tuple[str, str]:
    username = ""
    password = ""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return username, password

    try:
        parser = ConfigParser()
        parser.read_string(text)
        if parser.has_section("login"):
            user = (parser.get("login", "username", fallback="") or "").strip()
            pwd = (parser.get("login", "password", fallback="") or "").strip()
            if user and pwd:
                return user, pwd
    except Exception:
        pass

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("[") and line.endswith("]"):
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "CRM_USERNAME" and value:
            username = value
        elif key == "CRM_PASSWORD" and value:
            password = value
        elif key.lower() == "username" and value and not username:
            username = value
        elif key.lower() == "password" and value and not password:
            password = value
    return username, password


def load_dotenv_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from a .env file (no quotes required)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_env_file_path(config_file: Path, env_path_raw: str = "") -> Path:
    """Resolve env_file= from Config.txt relative to that config file's folder."""
    raw = (env_path_raw or _DEFAULT_ENV_NAME).strip() or _DEFAULT_ENV_NAME
    path = Path(raw)
    if not path.is_absolute():
        path = Path(config_file).parent / path
    return path


def env_lookup_chain(config_file: Path, env_path_raw: str = "") -> dict[str, str]:
    """Load .env from portable bot locations. First non-empty value per key wins.

    Order: path from Config [twilio] env_file → bot root → source/ → hub root.
    """
    config_file = Path(config_file)
    bot_root = bot_root_from_source(config_file.parent)
    values: dict[str, str] = {}
    candidates: list[Path] = [
        resolve_env_file_path(config_file, env_path_raw),
        bot_root / _DEFAULT_ENV_NAME,
        bot_root / "source" / _DEFAULT_ENV_NAME,
    ]
    try:
        from command_center.paths import hub_root

        candidates.append(hub_root() / _DEFAULT_ENV_NAME)
    except Exception:
        pass

    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        for key, value in load_dotenv_file(resolved).items():
            if value and (key not in values or not str(values.get(key, "")).strip()):
                values[key] = value
    return values


def read_crm_credentials(caller_file: str, config_path: Path | None = None) -> tuple[str, str]:
    """Read CRM login from bot config ([login] or CRM_USERNAME/CRM_PASSWORD)."""
    username = ""
    password = ""
    paths: list[Path] = []
    if config_path is not None:
        paths.append(Path(config_path))
    for candidate in config_search_paths(caller_file):
        if config_path is None or candidate.resolve() != Path(config_path).resolve():
            paths.append(candidate)
    for path in paths:
        user, pwd = _parse_crm_kv_file(path)
        if user and not username:
            username = user
        if pwd and not password:
            password = pwd
        if username and password:
            break
    return username, password
