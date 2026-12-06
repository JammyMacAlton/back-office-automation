"""
Command Center entry point.

Implemented with pywebview (embedded web view). UI: ui/index.html.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import socket
import subprocess
import sys
import threading
import time
from configparser import ConfigParser
from pathlib import Path

# Ensure hub root (and command_center/) are importable in source + frozen modes.
_CC_DIR = Path(__file__).resolve().parent
if str(_CC_DIR) not in sys.path:
    sys.path.insert(0, str(_CC_DIR))

from paths import hub_root, is_frozen, shutdown_flag_path, ui_index_path  # noqa: E402

_HUB_ROOT = hub_root()
if str(_HUB_ROOT) not in sys.path:
    sys.path.insert(0, str(_HUB_ROOT))


def _bootstrap_frozen_hub() -> None:
    """Ensure bot adapters can import command_center.* beside the portable exe."""
    if not is_frozen():
        return
    cc_lib = _HUB_ROOT / "command_center" / "isolated_import.py"
    if not cc_lib.is_file():
        return
    hub_str = str(_HUB_ROOT)
    if hub_str not in sys.path:
        sys.path.insert(0, hub_str)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and meipass not in sys.path:
        sys.path.insert(1, meipass)


_bootstrap_frozen_hub()

import webview  # noqa: E402

from cleanup import kill_chromedriver_leftovers  # noqa: E402
from job_manager import JobManager  # noqa: E402
from fleet_jobs import FleetJobRunner, FleetUpdater  # noqa: E402
from fleet_jobs import open_all as fleet_open_all_signal  # noqa: E402
from fleet_jobs import open_pc as fleet_open_pc_signal  # noqa: E402
from memory_stats import get_memory_stats  # noqa: E402
from publish_sync import (  # noqa: E402
    cc_version,
    fleet_write_dirs,
    get_publish_log,
    get_publish_status_enriched,
    is_hub_admin,
    kill_all_command_centers as fleet_kill_all_command_centers,
    overlay_local_job,
    set_launches_allowed,
    start_publish,
    this_copy_fleet_dir,
    write_fleet_heartbeat,
)
try:
    import onedrive_health  # noqa: E402
except ImportError:
    from command_center import onedrive_health  # type: ignore[no-redef]
try:
    from fleet_telemetry import (
        mark_closed,
        read_telemetry,
        record_bot_event,
        sync_fleet_presence,
    )
except ImportError:
    from command_center.fleet_telemetry import (  # type: ignore[no-redef]
        mark_closed,
        read_telemetry,
        record_bot_event,
        sync_fleet_presence,
    )
try:
    from fleet_rpc import fleet_rpc_call, poll_and_handle
except ImportError:
    from command_center.fleet_rpc import fleet_rpc_call, poll_and_handle  # type: ignore[no-redef]
from registry import BotEntry, ensure_adapter, get_bot, load_registry  # noqa: E402
from twilio_notify import parse_notify_phone_count  # noqa: E402
from user_prefs import (  # noqa: E402
    append_history,
    clear_history,
    get_last_csv,
    list_history,
    patch_history_output_paths,
    resolve_latest_complete_output,
    set_last_csv,
)
from patch_notes import list_releases  # noqa: E402

UI_INDEX = ui_index_path()

TEMPLATE_CSV_TEXT = "QuoteId\n"

_COMMON_CONFIG_RELS = (
    "Config.txt",
    "config.txt",
    "config.ini",
    "source/Config.txt",
    "source/config.txt",
    "source/config.ini",
)


def _parse_notify_phone_count(config_path: Path) -> int:
    """Count unique non-empty phones from [twilio] notify_phones / notify_phone."""
    try:
        return parse_notify_phone_count(config_path)
    except Exception:
        return 0


def _twilio_info_for_bot(entry: BotEntry) -> dict:
    """Return {integrated, notify_count} — never includes phone numbers."""
    seen: set[Path] = set()
    candidates: list[Path] = []
    for rel in entry.manifest.get("config_files") or []:
        candidates.append(entry.root / rel)
    for rel in _COMMON_CONFIG_RELS:
        candidates.append(entry.root / rel)

    notify_count = 0
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen or not path.is_file():
            continue
        seen.add(resolved)
        notify_count = max(notify_count, _parse_notify_phone_count(path))

    # Badge when people are attached (phone numbers never returned to UI).
    return {"integrated": notify_count > 0, "notify_count": notify_count}


def _email_notify_module_exists(entry: BotEntry) -> bool:
    for rel in (
        "source/email_notify.py",
        "email_notify.py",
        "python_src/email_notify.py",
    ):
        if (entry.root / rel).is_file():
            return True
    return False


def _parse_email_recipient_count(config_path: Path) -> int:
    """Count to_emails when [email] is enabled and SMTP basics are present."""
    parser = ConfigParser()
    try:
        read = parser.read(config_path, encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        return 0
    except Exception:
        return 0
    if not read or not parser.has_section("email"):
        return 0
    try:
        if not parser.getboolean("email", "enabled", fallback=False):
            return 0
        required = ("smtp_host", "smtp_user", "smtp_password", "from_email")
        if not all(parser.get("email", key, fallback="").strip() for key in required):
            return 0
        raw = parser.get("email", "to_emails", fallback="").strip()
    except Exception:
        return 0
    emails: set[str] = set()
    for part in raw.replace(";", ",").replace("\n", ",").split(","):
        addr = part.strip()
        if addr:
            emails.add(addr)
    return len(emails)


def _email_info_for_bot(entry: BotEntry) -> dict:
    """Return {integrated, recipient_count} — never includes addresses."""
    if not _email_notify_module_exists(entry):
        return {"integrated": False, "recipient_count": 0}

    seen: set[Path] = set()
    candidates: list[Path] = []
    for rel in entry.manifest.get("config_files") or []:
        candidates.append(entry.root / rel)
    for rel in _COMMON_CONFIG_RELS:
        candidates.append(entry.root / rel)

    recipient_count = 0
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen or not path.is_file():
            continue
        seen.add(resolved)
        recipient_count = max(recipient_count, _parse_email_recipient_count(path))

    return {"integrated": recipient_count > 0, "recipient_count": recipient_count}


class Api:
    """Exposed to the UI as `window.pywebview.api.*` (see ui/index.html)."""

    def __init__(self) -> None:
        self.window: "webview.Window | None" = None
        self.job_manager = JobManager()
        self.job_manager.set_event_handler(self._on_event)
        self._bots: dict[str, BotEntry] = {}
        self._last_output_path: str | None = None
        self._last_output_paths: dict[str, str] = {}
        self._last_output_bot_id: str | None = None
        self._run_meta: dict = {}
        # Set by fleet_rpc close_cc: close this PC only (shutdown.flag closes the whole share).
        self._close_requested = False
        self._fleet_jobs = FleetJobRunner(_HUB_ROOT)
        self._fleet_updater = FleetUpdater(_HUB_ROOT)
        self._load_bots()
        self.job_manager.abandon_dead_job()
        self._write_fleet()

    def set_window(self, window: "webview.Window") -> None:
        self.window = window
        if self.job_manager.abandon_dead_job():
            self._write_fleet()

    def _load_bots(self) -> None:
        for entry in load_registry(load_adapters=False):
            self._bots[entry.id] = entry

    def _ensure_adapter(self, bot_id: str) -> BotEntry | None:
        entry = self._bots.get(bot_id)
        if not entry:
            return None
        ensure_adapter(entry)
        return entry

    def _write_bot_load_errors(self) -> None:
        load_errors: dict[str, str] = {}
        for entry in self._bots.values():
            err = entry.manifest.get("_load_error")
            if err:
                load_errors[entry.id] = str(err)
        try:
            diag = _HUB_ROOT / "bot_load_errors.json"
            if load_errors:
                diag.write_text(json.dumps(load_errors, indent=2), encoding="utf-8")
            elif diag.is_file():
                diag.unlink()
        except OSError:
            pass

    def _preload_adapters_async(self) -> None:
        """Warm adapters after the window is up so runs start without extra delay."""

        def run() -> None:
            for entry in self._bots.values():
                ensure_adapter(entry)
            self._write_bot_load_errors()

        threading.Thread(target=run, daemon=True, name="adapter-preload").start()

    # -- called from JS --------------------------------------------------

    def list_bots(self) -> list[dict]:
        out = []
        for entry in self._bots.values():
            m = entry.manifest
            out.append(
                {
                    "id": entry.id,
                    "name": m.get("name", entry.folder),
                    "version": m.get("version", ""),
                    "description": m.get("description", ""),
                    "badge": m.get("badge", "?"),
                    "color": m.get("color", "#4fb3e6"),
                    "category": m.get("category", "Other"),
                    "capabilities": m.get("capabilities", []),
                    "inputs": m.get("inputs", []),
                    "outputs": m.get("outputs", []),
                    "results_ui": m.get("results_ui"),
                    "config_files": m.get("config_files", []),
                    "error": m.get("_load_error"),
                    "last_csv": get_last_csv(entry.id),
                    "twilio": _twilio_info_for_bot(entry),
                    "email": _email_info_for_bot(entry),
                }
            )
        return out

    def get_bot_about(self, bot_id: str) -> dict:
        entry = self._bots.get(bot_id)
        if not entry:
            return {"ok": False, "text": ""}
        readme = entry.root / "README.md"
        text = ""
        if readme.is_file():
            try:
                text = readme.read_text(encoding="utf-8")
            except OSError as exc:
                return {"ok": False, "text": str(exc)}
        return {"ok": True, "text": text or (entry.manifest.get("description") or "")}

    def check_config(self, bot_id: str) -> dict:
        entry = self._bots.get(bot_id)
        if not entry:
            return {"ok": False, "warnings": ["Unknown bot"], "missing": []}
        missing: list[str] = []
        for rel in entry.manifest.get("config_files") or []:
            path = entry.root / rel
            if not path.is_file():
                missing.append(rel)
        warnings = []
        if missing:
            warnings.append(
                "Missing config file(s): "
                + ", ".join(missing)
                + ". Add credentials before starting a real run."
            )
        return {"ok": len(missing) == 0, "warnings": warnings, "missing": missing}

    def browse_csv(self) -> str | None:
        if not self.window:
            return None
        result = self.window.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=("CSV Files (*.csv)", "All files (*.*)"),
        )
        if not result:
            return None
        return result[0]

    def remember_csv(self, bot_id: str, csv_path: str) -> dict:
        if bot_id and csv_path:
            set_last_csv(bot_id, csv_path)
        return {"ok": True}

    def preview_csv(self, bot_id: str, csv_path: str) -> dict:
        entry = self._ensure_adapter(bot_id)
        if not entry:
            return {"ok": False, "error": "unknown bot"}
        if entry.manifest.get("_load_error"):
            return {"ok": False, "error": entry.manifest["_load_error"]}
        if not csv_path or not str(csv_path).strip():
            return {"ok": False, "error": "No CSV path provided."}
        from input_preview import preview_input_rows

        return preview_input_rows(entry.adapter, str(csv_path))

    def scan_csv(self, bot_id: str, csv_path: str) -> dict:
        entry = self._ensure_adapter(bot_id)
        if not entry:
            return {"ok": False, "row_count": 0, "warnings": [], "errors": ["unknown bot"], "stats": {}}
        if entry.manifest.get("_load_error"):
            return {
                "ok": False,
                "row_count": 0,
                "warnings": [],
                "errors": [entry.manifest["_load_error"]],
                "stats": {},
            }
        if not csv_path or not str(csv_path).strip():
            return {
                "ok": False,
                "row_count": 0,
                "warnings": [],
                "errors": ["No CSV path provided."],
                "stats": {},
            }
        scan_fn = getattr(entry.adapter, "scan_input", None)
        if callable(scan_fn):
            try:
                return scan_fn(str(csv_path), manifest=entry.manifest)
            except TypeError:
                return scan_fn(str(csv_path))
        from command_center.input_scan import scan_file

        return scan_file(
            Path(str(csv_path)),
            bot_id=entry.id,
            bot_name=str(entry.manifest.get("name") or entry.folder),
            manifest=entry.manifest,
        )

    def use_template(self, bot_id: str) -> dict:
        entry = self._ensure_adapter(bot_id)
        if not entry:
            return {"ok": False, "error": "unknown bot"}
        if entry.manifest.get("_load_error"):
            return {"ok": False, "error": entry.manifest["_load_error"]}
        target = entry.root / "input_template.csv"
        # Bot-specific example (Apply: full payment-method columns); else QuoteId stub.
        ensure = getattr(entry.adapter, "ensure_input_template", None) if entry.adapter else None
        if callable(ensure):
            try:
                path = ensure()
                if path:
                    target = Path(path)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": str(exc)}
        elif not target.is_file():
            try:
                target.write_text(TEMPLATE_CSV_TEXT, encoding="utf-8")
            except OSError as exc:
                return {"ok": False, "error": str(exc)}
        template_warning = getattr(entry.adapter, "_template_warning", None) if entry.adapter else None
        set_last_csv(bot_id, str(target))
        opened = self.open_path(str(target), reveal=False)
        return {
            "ok": True,
            "path": str(target),
            "opened": bool(opened.get("ok")),
            "open_error": opened.get("error"),
            "warning": template_warning,
        }

    def paste_quotes_csv(self, bot_id: str, text: str) -> dict:
        """
        Turn pasted QuoteIds into a real CSV next to the bot, then run like a file.
        Accepts one-per-line, commas, semicolons, or whitespace.
        Opt-in via bot capability `paste_quoteids` (not for Apply bots).
        """
        entry = self._bots.get(bot_id)
        if not entry:
            return {"ok": False, "error": "unknown bot"}
        caps = list((entry.manifest or {}).get("capabilities") or [])
        if "paste_quoteids" not in caps:
            return {
                "ok": False,
                "error": "Paste QuoteIds is not available for this bot. Choose a CSV/XLSX file.",
            }
        raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
        tokens: list[str] = []
        for part in raw.replace(";", ",").replace("\t", ",").split("\n"):
            for piece in part.split(","):
                for bit in piece.split():
                    tok = bit.strip().strip('"').strip("'")
                    if tok:
                        tokens.append(tok)
        # Drop a header if they pasted "QuoteId" as the first cell
        if tokens and tokens[0].lower().replace("_", "").replace("-", "") in {
            "quoteid",
            "policyid",
            "loanid",
        }:
            tokens = tokens[1:]
        # Dedupe, keep order
        seen: set[str] = set()
        quotes: list[str] = []
        for tok in tokens:
            if tok not in seen:
                seen.add(tok)
                quotes.append(tok)
        if not quotes:
            return {"ok": False, "error": "No QuoteIds found in paste."}
        stamp = time.strftime("%Y%m%d_%H%M%S")
        target = entry.root / f"paste_quotes_{stamp}.csv"
        try:
            lines = ["QuoteId"] + quotes
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        set_last_csv(bot_id, str(target))
        return {"ok": True, "path": str(target), "count": len(quotes)}

    def start_run(self, bot_id: str, job: dict) -> dict:
        entry = self._ensure_adapter(bot_id)
        if not entry:
            return {"ok": False, "errors": ["unknown bot"]}
        if entry.manifest.get("_load_error"):
            return {
                "ok": False,
                "errors": [entry.manifest["_load_error"]],
            }
        self._write_bot_load_errors()
        job = dict(job or {})
        job.setdefault("bot_id", bot_id)
        csv_path = job.get("csv_path")
        if csv_path:
            set_last_csv(bot_id, str(csv_path))
        self._run_meta = {
            "bot_id": bot_id,
            "bot_name": entry.manifest.get("name", entry.folder),
            "csv_path": csv_path,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._last_output_path = None
        self._last_output_paths = {}
        self._last_output_bot_id = None
        preflight_cleanup: dict = {}
        try:
            preflight_cleanup = kill_chromedriver_leftovers()
        except Exception:  # noqa: BLE001 — never block Start on cleanup failure
            pass
        result = self.job_manager.start(entry, job)
        if preflight_cleanup:
            result["preflight_cleanup"] = preflight_cleanup
        return result

    def stop_run(self) -> dict:
        # Kill workers and wait until they are dead, THEN Chrome cleanup —
        # otherwise a surviving worker respawns a browser and keeps scraping.
        result = self.job_manager.stop(force=True)
        cleanup = kill_chromedriver_leftovers()
        result["cleanup"] = cleanup
        return result

    def get_status(self) -> dict:
        status = self.job_manager.status()
        status["last_output_path"] = self._last_output_path
        status["last_output_paths"] = dict(self._last_output_paths)
        status["last_output_bot_id"] = self._last_output_bot_id
        status["cc_version"] = cc_version(_HUB_ROOT)
        try:
            status["onedrive"] = onedrive_health.status()
        except Exception:  # noqa: BLE001
            pass
        return status

    def get_publish_status(self) -> dict:
        status = get_publish_status_enriched(_HUB_ROOT)
        status["computers"] = overlay_local_job(
            status.get("computers") or [],
            self.job_manager.status(),
        )
        return status

    def get_fleet_telemetry(self, hostname: str = "", row_limit: int = 50) -> dict:
        """Remote run snapshot for a fleet PC (hub admin). Empty hostname = not supported yet."""
        host = str(hostname or "").strip()
        if not host:
            return {"ok": False, "error": "hostname required"}
        try:
            return read_telemetry(host, row_limit=max(5, min(int(row_limit or 50), 200)))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "hostname": host}

    def fleet_rpc(
        self,
        hostname: str = "",
        action: str = "",
        params: dict | None = None,
        timeout_sec: float = 120.0,
    ) -> dict:
        """Hub admin: submit Fleet RPC to a remote PC and wait for response."""
        if not is_hub_admin(_HUB_ROOT):
            return {"ok": False, "error": "Only the hub can send fleet RPC."}
        host = str(hostname or "").strip()
        act = str(action or "").strip()
        if not host:
            return {"ok": False, "error": "hostname required"}
        if not act:
            return {"ok": False, "error": "action required"}
        try:
            return fleet_rpc_call(
                host,
                act,
                dict(params or {}),
                timeout_sec=float(timeout_sec or 120.0),
                root=_HUB_ROOT,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "hostname": host, "action": act}

    # -- Computers tab: open signals + remote jobs (hub only) -------------

    def fleet_open_all(self) -> dict:
        if not is_hub_admin(_HUB_ROOT):
            return {"ok": False, "error": "Only the hub can open other computers."}
        return fleet_open_all_signal(_HUB_ROOT)

    def fleet_open_pc(self, hostname: str = "") -> dict:
        if not is_hub_admin(_HUB_ROOT):
            return {"ok": False, "error": "Only the hub can open other computers."}
        return fleet_open_pc_signal(_HUB_ROOT, hostname)

    def fleet_job_start(self, spec: dict | None = None) -> dict:
        if not is_hub_admin(_HUB_ROOT):
            return {"ok": False, "error": "Only the hub can run jobs on other computers."}
        return self._fleet_jobs.start(dict(spec or {}))

    def fleet_job_status(self) -> dict:
        return self._fleet_jobs.status()

    def fleet_job_cancel(self) -> dict:
        return self._fleet_jobs.cancel()

    def fleet_update_start(self, hosts: list | None = None) -> dict:
        """Publish if needed, then restart PCs that are behind - one at a time, never mid-run."""
        if not is_hub_admin(_HUB_ROOT):
            return {"ok": False, "error": "Only the hub can update other computers."}
        return self._fleet_updater.start([str(h) for h in (hosts or []) if h])

    def fleet_update_status(self) -> dict:
        return self._fleet_updater.status()

    def fleet_update_cancel(self) -> dict:
        return self._fleet_updater.cancel()

    def start_publish(self, target: str) -> dict:
        return start_publish(str(target or ""), root=_HUB_ROOT)

    def get_publish_log(self) -> dict:
        return get_publish_log()

    def get_patch_notes(self, limit: int = 100, bot_id: str = "", query: str = "") -> dict:
        try:
            releases = list_releases(
                limit=int(limit or 100),
                bot_id=str(bot_id or ""),
                query=str(query or ""),
                root=_HUB_ROOT,
            )
            return {"ok": True, "releases": releases}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "releases": []}

    def set_launches_allowed(self, allowed: bool) -> dict:
        return set_launches_allowed(bool(allowed), root=_HUB_ROOT)

    def kill_all_command_centers(self) -> dict:
        return fleet_kill_all_command_centers(root=_HUB_ROOT)

    def _bot_catalog(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        for entry in self._bots.values():
            m = entry.manifest
            out[entry.id] = {
                "name": str(m.get("name") or entry.folder),
                "version": str(m.get("version") or ""),
            }
        return out

    def _write_fleet(self) -> None:
        try:
            status = self.job_manager.status()
            write_fleet_heartbeat(
                job_status=status,
                bot_catalog=self._bot_catalog(),
                root=_HUB_ROOT,
            )
            sync_fleet_presence(status, self._bot_catalog())
        except Exception:  # noqa: BLE001 — heartbeat must never crash the hub
            pass

    def get_memory_stats(self) -> dict:
        """Live system RAM + CPU + Chrome/chromedriver working-set snapshot for the telemetry strip."""
        return get_memory_stats()

    def open_path(self, path: str, reveal: bool = False) -> dict:
        """Open a file, or reveal it in Explorer when reveal=True."""
        if not path:
            return {"ok": False, "error": "No path"}
        # Prefer newest COMPLETE_* sibling (Excel-lock stamped fallbacks).
        resolved = resolve_latest_complete_output(path) or path
        p = Path(resolved)
        if not p.exists():
            return {"ok": False, "error": f"Not found: {resolved}"}
        try:
            if reveal and sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", str(p.resolve())])
            elif reveal:
                os.startfile(str(p.parent))  # type: ignore[attr-defined]
            else:
                os.startfile(str(p))  # type: ignore[attr-defined]
            return {"ok": True, "path": str(p)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def open_last_output(self, reveal: bool = False) -> dict:
        return self.open_path(self._last_output_path or "", reveal=reveal)

    def get_history(self) -> list[dict]:
        patch_history_output_paths()
        rows = list_history(20)
        for row in rows:
            raw = row.get("output_path") or ""
            if raw:
                resolved = resolve_latest_complete_output(raw)
                if resolved:
                    row["output_path"] = resolved
        return rows

    def clear_run_history(self) -> dict:
        """Clear Recent runs list in user_state.json (keeps last_csv prefs)."""
        n = clear_history()
        return {"ok": True, "cleared": n}

    def get_run_errors(self, path: str | None = None, bot_id: str | None = None) -> dict:
        """
        Read explained outcomes from a COMPLETE CSV and return plain-English causes.
        Defaults to the last run output path when path is omitted.
        """
        raw = (path or "").strip() or (self._last_output_path or "")
        if not raw:
            return {
                "ok": False,
                "error": "No output file yet. Finish a run first.",
                "errors": [],
                "count": 0,
            }
        resolved = resolve_latest_complete_output(raw) or raw
        bot_folder: str | None = None
        active_bot_id = (bot_id or self._last_output_bot_id or "").strip()
        if active_bot_id:
            entry = get_bot(active_bot_id)
            if entry:
                bot_folder = entry.folder
        return read_run_outcomes(resolved, bot_folder=bot_folder)

    def get_run_review(
        self,
        path: str | None = None,
        bot_id: str | None = None,
        tab: str = "errors",
    ) -> dict:
        """Payment-bot run review: summary header + capped tab rows."""
        raw = (path or "").strip() or (self._last_output_path or "")
        if not raw:
            return {
                "ok": False,
                "error": "No output file yet. Finish a run first.",
                "rows": [],
                "tab_counts": {},
            }
        resolved = resolve_latest_complete_output(raw) or raw
        bot_folder: str | None = None
        active_bot_id = (bot_id or self._last_output_bot_id or "").strip()
        if active_bot_id:
            entry = get_bot(active_bot_id)
            if entry:
                bot_folder = entry.folder
        return read_run_review(resolved, bot_folder=bot_folder, tab=tab or "errors")

    def restart_app(self) -> dict:
        """
        Relaunch Command Center (picks up code/UI updates) and exit this process.
        Stops an active job first when possible.
        """
        if self.job_manager.is_running():
            try:
                self.stop_run()
            except Exception:  # noqa: BLE001
                pass

        root = hub_root()
        launch_bat = root / "Launch Command Center.bat"
        creationflags = 0
        if sys.platform == "win32":
            creationflags = (
                subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
            )

        try:
            if is_frozen():
                # Portable exe — relaunch the same binary (no bat / Python required).
                subprocess.Popen(
                    [sys.executable],
                    cwd=str(root),
                    creationflags=creationflags,
                    close_fds=True,
                )
            elif launch_bat.is_file() and sys.platform == "win32":
                # `start` opens a new console so the new instance is independent.
                subprocess.Popen(
                    ["cmd.exe", "/c", "start", "", str(launch_bat)],
                    cwd=str(root),
                    creationflags=creationflags,
                    close_fds=True,
                )
            else:
                subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve())],
                    cwd=str(root),
                    creationflags=creationflags,
                    close_fds=True,
                )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

        def _quit() -> None:
            time.sleep(0.5)
            try:
                if self.window is not None:
                    self.window.destroy()
            except Exception:  # noqa: BLE001
                pass
            os._exit(0)

        threading.Thread(target=_quit, daemon=True).start()
        return {"ok": True}

    # -- internal ----------------------------------------------------------

    def _guess_complete_output(self) -> str | None:
        """Newest <input>_COMPLETE* file written since this run started, beside the input CSV."""
        try:
            csv_path = Path(str(self._run_meta.get("csv_path") or ""))
            started = time.mktime(
                time.strptime(str(self._run_meta.get("started_at")), "%Y-%m-%d %H:%M:%S")
            )
            if not csv_path.name or not csv_path.parent.is_dir():
                return None
            candidates = [
                p
                for p in csv_path.parent.glob(f"{csv_path.stem}_COMPLETE*")
                if p.is_file() and p.stat().st_mtime >= started - 5
            ]
            if not candidates:
                return None
            return str(max(candidates, key=lambda p: p.stat().st_mtime))
        except Exception:  # noqa: BLE001
            return None

    def _on_event(self, event: dict) -> None:
        etype = event.get("type")
        if etype == "done":
            out = event.get("output_path")
            if not out and not event.get("stopped"):
                out = self._guess_complete_output()
            if out:
                try:
                    out = resolve_latest_complete_output(out) or out
                except Exception:  # noqa: BLE001
                    pass
                self._last_output_path = out
                event["output_path"] = out
            raw_paths = event.get("output_paths")
            if isinstance(raw_paths, dict):
                resolved_paths: dict[str, str] = {}
                for key, path in raw_paths.items():
                    if not path:
                        continue
                    try:
                        resolved = resolve_latest_complete_output(path) or path
                        if Path(resolved).is_file():
                            resolved_paths[str(key)] = resolved
                    except Exception:  # noqa: BLE001
                        continue
                if resolved_paths:
                    self._last_output_paths = resolved_paths
                    event["output_paths"] = resolved_paths
            bot_id = event.get("bot_id") or self._run_meta.get("bot_id")
            if bot_id and (out or self._last_output_paths):
                self._last_output_bot_id = str(bot_id)
            try:
                append_history(
                    {
                        **self._run_meta,
                        "state": "stopped" if event.get("stopped") else "done",
                        "message": event.get("message", ""),
                        "output_path": out or self._last_output_path,
                        "output_paths": dict(self._last_output_paths),
                        "counters": event.get("counters") or {},
                    }
                )
            except Exception:  # noqa: BLE001 — a locked user_state.json must not block auto-open
                pass
            # Auto-open output — on Stop, still open note-scrape CSV so partial export is visible.
            open_target = out
            if event.get("stopped"):
                notes_out = (event.get("output_paths") or {}).get("notes_scrape") or ""
                if notes_out and Path(notes_out).is_file():
                    open_target = notes_out
            if open_target and (
                not event.get("stopped") or "_NOTES" in Path(open_target).name.upper()
            ):
                try:
                    self.open_path(open_target, reveal=False)
                except Exception:  # noqa: BLE001 — never crash the event bus
                    pass
            try:
                cleanup = kill_chromedriver_leftovers()
                event["cleanup"] = cleanup
            except Exception:  # noqa: BLE001 — leftover Chrome must not crash the hub
                pass
        elif etype == "error":
            try:
                append_history(
                    {
                        **self._run_meta,
                        "state": "error",
                        "message": event.get("message", ""),
                        "output_path": self._last_output_path,
                    }
                )
            except Exception:  # noqa: BLE001
                pass
            try:
                event["cleanup"] = kill_chromedriver_leftovers()
            except Exception:  # noqa: BLE001
                pass

        if not self.window:
            pass
        else:
            try:
                self.window.evaluate_js(f"window.onBotEvent({json.dumps(event)})")
            except Exception:  # noqa: BLE001
                pass
        try:
            record_bot_event(
                event,
                self.job_manager.status(),
                self._run_meta,
                self._bot_catalog(),
            )
        except Exception:  # noqa: BLE001 — telemetry must never crash the event bus
            pass


def _fleet_upkeep_async() -> None:
    """Hub only: clear OneDrive conflict copies + dead RPC files. Off-thread."""
    def run() -> None:
        try:
            if is_hub_admin(_HUB_ROOT):
                onedrive_health.cleanup_fleet(fleet_write_dirs(_HUB_ROOT))
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=run, name="fleet-upkeep", daemon=True).start()


def _heartbeat(window: "webview.Window", api: Api) -> None:
    flag = shutdown_flag_path()
    ticks = 0
    api._preload_adapters_async()
    api._write_fleet()
    # Fleet files must never become cloud-only placeholders: reading one of those
    # blocks for ~60s, and they can jam OneDrive itself.
    try:
        onedrive_health.pin_folders(fleet_write_dirs(_HUB_ROOT))
    except Exception:  # noqa: BLE001
        pass
    _fleet_upkeep_async()
    own_heartbeat = this_copy_fleet_dir(_HUB_ROOT) / f"{socket.gethostname()}.json"
    while True:
        time.sleep(1.0)
        ticks += 1
        # Closing the window must not leave a headless process that blocks relaunch.
        if not webview.windows:
            os._exit(0)
        try:
            if flag.is_file():
                try:
                    window.destroy()
                except Exception:  # noqa: BLE001
                    pass
                os._exit(0)
        except OSError:
            pass
        try:
            poll_and_handle(api, root=_HUB_ROOT)
        except Exception:  # noqa: BLE001 — RPC poll must never crash heartbeat
            pass
        if getattr(api, "_close_requested", False):
            # Reply is already written. destroy() runs the normal close path (stop run,
            # idle heartbeat, telemetry closed) and its `closed` event exits; the sleep
            # is only a fallback if the window never closes.
            try:
                window.destroy()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(20.0)
            os._exit(0)
        if ticks % 15 == 0:
            try:
                if api.job_manager.reconcile_ghost_job():
                    api._write_fleet()
            except Exception:  # noqa: BLE001 — stale-job clear must not kill heartbeat
                pass
            api._write_fleet()
        if ticks % 30 == 0:
            # Is OneDrive actually uploading our heartbeat? Restarts it if stalled.
            onedrive_health.check_heartbeat_sync(own_heartbeat)
        if ticks % 600 == 0:
            _fleet_upkeep_async()


_REMOTE_DEBUG_PORT = 9229


def _truthy_env(name: str) -> bool:
    value = os.environ.get(name, "").strip().casefold()
    return value in ("1", "true", "yes", "on")


def _apply_webview2_remote_debug() -> None:
    """Enable CDP on WebView2 when CC_REMOTE_DEBUG=1 (automation / Grok bot)."""
    if not _truthy_env("CC_REMOTE_DEBUG"):
        return
    flag = f"--remote-debugging-port={_REMOTE_DEBUG_PORT}"
    existing = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    if flag not in existing:
        merged = f"{existing} {flag}".strip() if existing else flag
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = merged
    message = f"Command Center: DevTools listening on {_REMOTE_DEBUG_PORT} (CC_REMOTE_DEBUG=1)"
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        pass
    try:
        log_path = _HUB_ROOT / "command_center" / "cc_remote_debug.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def main() -> None:
    _apply_webview2_remote_debug()
    api = Api()
    window = webview.create_window(
        "Command Center",
        str(UI_INDEX),
        width=1280,
        height=900,
        min_size=(1040, 720),
        background_color="#0d1117",
        js_api=api,
    )
    window.events.loaded += lambda: api.set_window(window)

    def _on_closing() -> None:
        try:
            from command_center.fleet_telemetry import flush_pending
        except ImportError:
            from fleet_telemetry import flush_pending  # type: ignore[no-redef]
        # Closing the window used to go straight to os._exit(0) below with a run
        # still live: the bot workers were orphaned and kept their chromedrivers
        # open indefinitely (found 2026-09-30: 4 idle workers + 4 drivers, parent
        # long gone). Same order as stop_run(): kill workers, THEN Chrome cleanup.
        try:
            if api.job_manager.is_running():
                api.job_manager.stop(force=True)
        except Exception:
            pass
        try:
            kill_chromedriver_leftovers()
        except Exception:
            pass
        try:
            write_fleet_heartbeat(
                job_status={"state": "idle"},
                bot_catalog=api._bot_catalog(),
                root=_HUB_ROOT,
                cc_open=False,  # the hub can tell "closed" from "gone quiet"
            )
        except Exception:
            pass
        try:
            mark_closed()
        except Exception:
            pass
        try:
            flush_pending()
        except Exception:
            pass

    window.events.closing += _on_closing
    window.events.closed += lambda: os._exit(0)
    webview.start(_heartbeat, (window, api))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
