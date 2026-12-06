from __future__ import annotations

import configparser
from pathlib import Path
from typing import Any


BOT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = BOT_ROOT / "config.ini"


def load_config(path: Path | None = None) -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    cfg_path = Path(path) if path else DEFAULT_CONFIG
    if not cfg_path.is_file():
        example = BOT_ROOT / "config.example.ini"
        raise FileNotFoundError(
            f"Missing {cfg_path}. Copy config.example.ini to config.ini and edit paths."
            if not example.is_file()
            else f"Missing {cfg_path}. Copy {example.name} to config.ini and edit paths."
        )
    cfg.read(cfg_path, encoding="utf-8-sig")
    return cfg


def get(cfg: configparser.ConfigParser, section: str, key: str, fallback: str = "") -> str:
    return (cfg.get(section, key, fallback=fallback) or "").strip()


def get_bool(cfg: configparser.ConfigParser, section: str, key: str, fallback: bool = False) -> bool:
    return cfg.getboolean(section, key, fallback=fallback)


def get_int(cfg: configparser.ConfigParser, section: str, key: str, fallback: int = 0) -> int:
    return cfg.getint(section, key, fallback=fallback)


def downloads_dir(cfg: configparser.ConfigParser) -> Path:
    custom = get(cfg, "paths", "bot_downloads")
    if custom:
        return Path(custom)
    return Path(get(cfg, "paths", "downloads") or str(Path.home() / "Downloads"))


def workbook_path(cfg: configparser.ConfigParser) -> Path:
    return Path(get(cfg, "paths", "workbook"))


def read_ini_section(path: Path, section: str) -> dict[str, str]:
    """Read username/password style keys from an external ini (never log values)."""
    p = configparser.RawConfigParser()  # no % interpolation (passwords may contain %)
    p.read(path, encoding="utf-8-sig")
    if section not in p:
        raise KeyError(f"Section [{section}] not found in {path}")
    return {k: v for k, v in p.items(section)}


def read_privatecompany4_creds(cfg: configparser.ConfigParser | None = None, path: Path | None = None) -> dict[str, str]:
    """Read [privatecompany4_login] email and password from privatecompany4_config.ini (never log values)."""
    if path is None:
        raw = get(cfg, "privatecompany4", "privatecompany4_config") if cfg is not None else ""
        path = Path(raw) if raw else (BOT_ROOT.parent / "PC2 Cron Chain" / "privatecompany4_config.ini")
    if not path.is_file():
        raise FileNotFoundError(f"PrivateCompany4 config not found: {path}")
    vals = read_ini_section(path, "privatecompany4_login")
    email = (vals.get("username") or vals.get("email") or "").strip()
    pwd = (vals.get("password") or "").strip()
    if not email or not pwd:
        missing = [k for k, v in (("email", email), ("password", pwd)) if not v]
        raise ValueError(
            f"PrivateCompany4 credentials incomplete in {path} [privatecompany4_login] (missing/empty: {', '.join(missing)})"
        )
    return {"email": email, "username": email, "password": pwd}

def parse_privatecompany7_privatecompany1_creds(path: Path) -> dict[str, str]:
    """Parse Desktop privatecompany7config.txt PrivateCompany1 Crm block for <privatecompany1_ftp_user> FTP login."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    in_privatecompany1 = False
    user = pwd = None
    for line in lines:
        low = line.strip().lower()
        if "privatecompany1" in low and "crm" in low:
            in_privatecompany1 = True
            continue
        if not in_privatecompany1:
            continue
        if low.startswith("username"):
            user = line.split(":", 1)[-1].strip() if ":" in line else line.split(None, 1)[-1].strip()
        elif low.startswith("password"):
            pwd = line.split(":", 1)[-1].strip() if ":" in line else line.split(None, 1)[-1].strip()
            break
    if not user or not pwd:
        raise ValueError(f"Could not parse PrivateCompany1 Crm credentials from {path}")
    return {"username": user, "password": pwd}


def as_run_options(cfg: configparser.ConfigParser, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    opts = {
        "mode": get(cfg, "run", "default_mode", "full"),
        "paste_only": get_bool(cfg, "run", "paste_only", False),
        "use_powershell_paste": get_bool(cfg, "run", "use_powershell_paste", True),
        "attach_existing_excel": get_bool(cfg, "run", "attach_existing_excel", True),
        "do_not_quit_excel": get_bool(cfg, "run", "do_not_quit_excel", True),
        "workbook": workbook_path(cfg),
        "downloads": downloads_dir(cfg),
        "pre_save_settle_seconds": get_int(cfg, "run", "pre_save_settle_seconds", 60),
        "pre_calc_settle_seconds": get_int(cfg, "run", "pre_calc_settle_seconds", 0),
        "safety_copy_dir": get(cfg, "run", "safety_copy_dir", ""),
        "safety_copy_keep": get_int(cfg, "run", "safety_copy_keep", 3),
        "ready_timeout_seconds": get_int(cfg, "run", "ready_timeout_seconds", 900),
        "ready_gate_timeout_seconds": get_int(cfg, "run", "ready_gate_timeout_seconds", 600),
        "ready_gate_stable_seconds": get_int(cfg, "run", "ready_gate_stable_seconds", 3),
        "step_pause_seconds": get_int(cfg, "run", "step_pause_seconds", 5),
        "post_calc_pause_seconds": get_int(cfg, "run", "post_calc_pause_seconds", 15),
        "save_retry_window_seconds": get_int(cfg, "run", "save_retry_window_seconds", 300),
        "save_retry_interval_seconds": get_int(cfg, "run", "save_retry_interval_seconds", 30),
        "in_use_recheck_seconds": get_int(cfg, "run", "in_use_recheck_seconds", 120),
        "in_use_max_wait_seconds": get_int(cfg, "run", "in_use_max_wait_seconds", 1200),
        "full_run_retries": get_int(cfg, "run", "full_run_retries", 1),
        "full_run_retry_wait_seconds": get_int(cfg, "run", "full_run_retry_wait_seconds", 180),
        "lock_stale_hours": get_int(cfg, "run", "lock_stale_hours", 2),
        "cron_fit_after_calc": get_bool(cfg, "run", "cron_fit_after_calc", False),
        "cron_fit_sheets": get(cfg, "run", "cron_fit_sheets", ""),
        # 2026-11-18 (Owner OK): fail-safe fit for Ops Lead's new tabs; errors are logged, never fail the run
        "cron_fit_soft_sheets": get(cfg, "run", "cron_fit_soft_sheets", "PrivateCompany3 0|spill|optional, 0 Pay PC2|spill|optional, PrivateCompany4 0 Pays|spill|optional, PrivateCompany4 1+ Delinquent|spill|optional"),
    }
    if overrides:
        opts.update({k: v for k, v in overrides.items() if v is not None})
    return opts
