"""Email notifications for Clark Kent run completion.

Run Analysis contract (Run_Analysis=Y):
  - ALWAYS use analysis_findings.deliver_analysis_findings_email (never deliver_run_email).
  - Body: S.D.I.R email header (no bot name line), metric table + TEAMS + AGENTS (SAMPLE v6).
  - Attachment: Sales Analysis - Findings.xlsx (Fixes, Detail, Agent Tally).
  - Recording Check issues (Missing recording, PrivateCompany7 down, no phone) count in Miss Recording
    and appear on the Fixes sheet with fix text "Verify call recording in PrivateCompany7".
  - Generic COMPLETE CSV must never be attached when run_analysis=True.
  - SDIR Findings send ONLY when PrivateCompany7 recordings succeeded (privatecompany7_recordings_ok is not False).
    Adapter finish holds send_email and writes "findings held: privatecompany7 failed" when PrivateCompany7 fails.
"""

from __future__ import annotations

import sys
from configparser import ConfigParser
from pathlib import Path
from typing import Any

from payment_core import resolve_config_path

_BOT_ROOT = Path(__file__).resolve().parents[1]
_HUB = _BOT_ROOT.parent.parent
if str(_HUB) not in sys.path:
    sys.path.insert(0, str(_HUB))
if str(_BOT_ROOT) not in sys.path:
    sys.path.insert(0, str(_BOT_ROOT))

from command_center.email_report import deliver_run_email  # noqa: E402

BOT_NAME = "Remove Processed Payments Bot"


class FindingsHeldError(RuntimeError):
    """SDIR Findings email held ? PrivateCompany7 recordings did not succeed."""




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
        "analysis_to_emails": _parse_email_list(
            parser.get("email", "analysis_to_emails", fallback="")
        ),
        "analysis_cc_emails": _parse_email_list(
            parser.get("email", "analysis_cc_emails", fallback="")
        ),
        "cc_emails": _parse_email_list(parser.get("email", "cc_emails", fallback="")),
        "use_tls": parser.getboolean("email", "use_tls", fallback=True),
        "affiliates": _parse_affiliates(parser),
    }


def _parse_affiliates(parser: ConfigParser) -> dict:
    """[sdir_affiliates]: enabled, cc, and TEAM = To list (in file order). Missing section = off."""
    if not parser.has_section("sdir_affiliates"):
        return {"enabled": False, "teams": {}, "cc": []}
    teams: dict[str, list[str]] = {}
    for key, value in parser.items("sdir_affiliates"):
        if key in ("enabled", "cc"):
            continue
        to = _parse_email_list(value)
        if to:
            teams[key.strip().upper()] = to
    return {
        "enabled": parser.getboolean("sdir_affiliates", "enabled", fallback=False),
        "teams": teams,
        "cc": _parse_email_list(parser.get("sdir_affiliates", "cc", fallback="")),
    }


def is_email_configured(settings: dict | None = None, config_path: Path | None = None) -> bool:
    settings = settings or load_email_settings(config_path)
    if not settings.get("enabled"):
        return False
    required = ("smtp_host", "smtp_user", "smtp_password", "from_email")
    return all(settings.get(key) for key in required) and bool(settings.get("to_emails"))


def _results_batch_is_analysis(results: list[dict] | None) -> bool:
    if not results:
        return False
    for row in results:
        steps = str(row.get("steps_run") or row.get("StepsRun") or "")
        if "CK-A" in steps:
            return True
        if str(row.get("Analysis_Overall") or row.get("ck_a_outcome") or "").strip():
            return True
    return False


def _send_affiliates(settings: dict, path: Path) -> list[dict[str, Any]]:
    """Team (affiliate) copies after the main Findings email. Never raises - the main email already went."""
    if not (settings.get("affiliates") or {}).get("enabled"):
        return []
    try:
        from analysis_findings import deliver_affiliate_findings_emails

        return deliver_affiliate_findings_emails(settings, path)
    except Exception as exc:  # noqa: BLE001
        return [{"team": "", "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}]


def send_results_email(
    csv_path: Path,
    results: list[dict],
    elapsed_seconds: float,
    worker_count: int,
    config_path: Path | None = None,
    *,
    extra_recipients: str | list[str] | None = None,
    run_analysis: bool = False,
    privatecompany7_recordings_ok: bool | None = None,
) -> dict[str, Any]:
    settings = load_email_settings(config_path)
    if not settings.get("enabled"):
        raise ValueError("Email delivery is disabled in config (email enabled = false).")
    if not is_email_configured(settings):
        raise ValueError(
            "Email is not fully configured. Set smtp_host, smtp_user, smtp_password, "
            "from_email, and to_emails in the [email] section."
        )
    path = Path(csv_path)
    try:
        from analysis_findings import csv_file_is_analysis, deliver_analysis_findings_email
    except ImportError as exc:
        csv_file_is_analysis = None  # type: ignore[assignment,misc]
        deliver_analysis_findings_email = None  # type: ignore[assignment,misc]
        import_err = str(exc)
    else:
        import_err = ""

    use_analysis = bool(
        run_analysis
        or _results_batch_is_analysis(results)
        or (csv_file_is_analysis and csv_file_is_analysis(path))
    )
    if use_analysis and privatecompany7_recordings_ok is False:
        raise FindingsHeldError("findings held: privatecompany7 failed")

    if use_analysis and deliver_analysis_findings_email:
        out = deliver_analysis_findings_email(
            settings,
            path,
            extra_recipients=extra_recipients,
        )
        out["email_path"] = "analysis_findings"
        out["affiliates"] = _send_affiliates(settings, path)
        return out

    if use_analysis and not deliver_analysis_findings_email:
        raise ImportError(
            f"Analysis email required but analysis_findings could not be imported: {import_err}"
        )

    out = deliver_run_email(
        settings,
        BOT_NAME,
        path,
        results,
        elapsed_seconds,
        worker_count,
        extra_recipients=extra_recipients,
    )
    out["email_path"] = "deliver_run_email"
    return out
