"""Shared-folder Fleet RPC — hub admin submits, each CC polls Requests/<hostname>/."""

from __future__ import annotations

import json
import logging
import re
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore

try:
    from publish_sync import (
        SHARED_DEST,
        cc_version,
        dest_exe_dir,
        fleet_write_dirs,
        install_root,
        is_hub_admin,
        this_copy_fleet_dir,
        usb_present,
        USB_DEST,
    )
except ImportError:
    from command_center.publish_sync import (  # type: ignore
        SHARED_DEST,
        cc_version,
        dest_exe_dir,
        fleet_write_dirs,
        install_root,
        is_hub_admin,
        this_copy_fleet_dir,
        usb_present,
        USB_DEST,
    )

try:
    from memory_stats import get_memory_stats
except ImportError:
    from command_center.memory_stats import get_memory_stats  # type: ignore

_LOG = logging.getLogger(__name__)

READ_ACTIONS = frozenset({"ping", "get_run_detail", "get_memory_stats"})
CONTROL_ACTIONS = frozenset({"open_cc", "start_job", "stop_run", "close_cc"})
ALL_ACTIONS = READ_ACTIONS | CONTROL_ACTIONS

_ALLOWLIST_NAME = "fleet_rpc_allowlist.json"
_SECRET_NAME = "fleet_rpc_secret.txt"
_PROCESSED_SUFFIX = ".processed"
_REQUEST_ID_RE = re.compile(r"^[\w\-]+$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _hostname() -> str:
    return socket.gethostname()


def _safe_segment(text: str) -> str:
    cleaned = "".join(c if c not in '<>:"/\\|?*' else "_" for c in (text or "").strip())
    return cleaned.strip(" .") or "Unknown"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, TypeError):
        return None


def _allowlist_path(root: Path | None = None) -> Path:
    candidates = [
        Path(__file__).resolve().parent / _ALLOWLIST_NAME,
        (root or hub_root()) / "command_center" / _ALLOWLIST_NAME,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def _secret_path(root: Path | None = None) -> Path:
    candidates = [
        Path(__file__).resolve().parent / _SECRET_NAME,
        (root or hub_root()) / "command_center" / _SECRET_NAME,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def load_allowlist(root: Path | None = None) -> dict[str, Any]:
    data = _read_json(_allowlist_path(root))
    if not data:
        return {"hub_hostnames": [], "bot_ids": []}
    hubs = data.get("hub_hostnames") or []
    bots = data.get("bot_ids") or []
    return {
        "hub_hostnames": [str(h).strip() for h in hubs if str(h).strip()],
        "bot_ids": [str(b).strip() for b in bots if str(b).strip()],
    }


def _load_secret(root: Path | None = None) -> str:
    path = _secret_path(root)
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _rpc_fleet_roots(root: Path | None = None) -> list[Path]:
    """Fleet/ roots for RPC — includes live dist exe folder (same fan-out as telemetry)."""
    base = root or hub_root()
    dirs: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = str(path).casefold()
        if key in seen:
            return
        seen.add(key)
        dirs.append(path)

    for path in fleet_write_dirs(base):
        add(path)
    inst = install_root(base)
    live = inst / "dist" / "Command Center" / "Fleet"
    if live.parent.is_dir():
        add(live)
    if is_hub_admin(base):
        if SHARED_DEST.exists():
            add(dest_exe_dir(SHARED_DEST) / "Fleet")
            add(SHARED_DEST / "Fleet")
        if usb_present() and USB_DEST.exists():
            add(dest_exe_dir(USB_DEST) / "Fleet")
            add(USB_DEST / "Fleet")
    return dirs


def _request_dirs_for_host(target_host: str, root: Path | None = None) -> list[Path]:
    host = _safe_segment(target_host)
    return [d / "Requests" / host for d in _rpc_fleet_roots(root)]


def _response_dirs_for_host(target_host: str, root: Path | None = None) -> list[Path]:
    host = _safe_segment(target_host)
    dirs: list[Path] = []
    seen: set[str] = set()
    for d in _rpc_fleet_roots(root):
        sub = d / "Responses" / host
        key = str(sub).casefold()
        if key in seen:
            continue
        seen.add(key)
        dirs.append(sub)
    return dirs


def _local_inbox(root: Path | None = None) -> Path:
    host = _safe_segment(_hostname())
    return this_copy_fleet_dir(root) / "Requests" / host


def _append_control_log(entry: dict[str, Any], root: Path | None = None) -> None:
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    host_dir = this_copy_fleet_dir(root) / "Telemetry" / _safe_segment(_hostname())
    try:
        host_dir.mkdir(parents=True, exist_ok=True)
        with (host_dir / "control_log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        _LOG.debug("control_log append failed", exc_info=True)


def _auth_request(req: dict[str, Any], root: Path | None = None) -> str | None:
    allow = load_allowlist(root)
    hubs = {h.casefold() for h in allow.get("hub_hostnames") or []}
    requested_by = str(req.get("requested_by") or "").strip()
    if not requested_by or requested_by.casefold() not in hubs:
        return "requester not in hub allowlist"
    secret = _load_secret(root)
    if secret:
        got = str(req.get("secret") or "").strip()
        if got != secret:
            return "secret mismatch"
    action = str(req.get("action") or "").strip()
    if action not in ALL_ACTIONS:
        return f"unknown action: {action}"
    return None


CONTROL_MAX_AGE_SEC = 15 * 60


def _request_age_sec(req: dict[str, Any], path: Path) -> float | None:
    """Seconds since the hub made this request (requested_at, else file mtime)."""
    raw = str(req.get("requested_at") or "").strip()
    try:
        made = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
        if made is not None and made.tzinfo is None:
            made = made.astimezone()
        if made is not None:
            return (datetime.now(timezone.utc) - made).total_seconds()
    except ValueError:
        pass
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


def _resolve_job_csv(csv_path: str, root: Path | None = None) -> str:
    """Absolute path of a start_job CSV on THIS PC.

    The hub cannot know where a coworker's OneDrive keeps the shared folder, so a
    relative path such as `Fleet\\Jobs\\x.csv` (with or without a leading slash)
    is looked up inside this PC's own copy of the shared drive. A path starting
    with a backslash used to resolve to `C:\\Fleet\\...`, which is why every remote
    start in the 2026-09-25 test was rejected. Absolute paths pass through.
    """
    text = str(csv_path or "").strip().strip('"')
    if not text:
        return ""
    direct = Path(text).expanduser()
    if direct.is_absolute() and direct.drive and direct.is_file():
        return str(direct)
    rel = text.replace("/", "\\").lstrip("\\")
    bases = []
    if SHARED_DEST.exists():
        bases += [SHARED_DEST, dest_exe_dir(SHARED_DEST)]
    base = root or hub_root()
    bases += [install_root(base), base]
    for b in bases:
        candidate = Path(b) / rel
        if candidate.is_file():
            return str(candidate)
    return text


def _csv_path_allowed(csv_path: str, root: Path | None = None) -> bool:
    try:
        resolved = Path(csv_path).expanduser().resolve()
    except OSError:
        return False
    if not resolved.is_file():
        return False
    text = str(resolved).casefold()
    roots = [
        str(hub_root()).casefold(),
        str(install_root(root or hub_root())).casefold(),
    ]
    if SHARED_DEST.exists():
        roots.append(str(SHARED_DEST).casefold())
        roots.append(str((SHARED_DEST / "Fleet" / "Jobs").resolve()).casefold())
    for prefix in roots:
        if prefix and text.startswith(prefix):
            return True
    if "\\fleet\\jobs\\" in text.replace("/", "\\"):
        return True
    return False


def _command_center_exe(root: Path | None = None) -> Path:
    base = root or hub_root()
    direct = base / "Command Center.exe"
    if direct.is_file():
        return direct
    inst = install_root(base)
    nested = inst / "dist" / "Command Center" / "Command Center.exe"
    if nested.is_file():
        return nested
    return direct


def _is_command_center_running() -> bool:
    try:
        out = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-Process 'Command Center' -ErrorAction SilentlyContinue | Measure-Object).Count",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        return int((out.stdout or "0").strip() or "0") > 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def submit_request(
    target_host: str,
    action: str,
    params: dict[str, Any] | None = None,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    base = root or hub_root()
    if not is_hub_admin(base):
        return {"ok": False, "error": "hub admin only"}
    action = str(action or "").strip()
    if action not in ALL_ACTIONS:
        return {"ok": False, "error": f"unknown action: {action}"}
    target = _safe_segment(target_host)
    if not target:
        return {"ok": False, "error": "hostname required"}
    req_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    secret = _load_secret(base)
    payload: dict[str, Any] = {
        "id": req_id,
        "action": action,
        "params": dict(params or {}),
        "requested_by": _hostname(),
        "requested_at": _now_iso(),
    }
    if secret:
        payload["secret"] = secret
    text = json.dumps(payload, indent=2) + "\n"
    written = 0
    for folder in _request_dirs_for_host(target, base):
        try:
            _atomic_write(folder / f"{req_id}.json", text)
            written += 1
        except OSError:
            _LOG.debug("request write failed: %s", folder, exc_info=True)
    if written == 0:
        return {"ok": False, "error": "no Fleet folder writable for request"}
    return {"ok": True, "request_id": req_id, "hostname": target, "action": action}


def read_response(
    target_host: str,
    request_id: str,
    *,
    root: Path | None = None,
) -> dict[str, Any] | None:
    rid = str(request_id or "").strip()
    if not rid or not _REQUEST_ID_RE.match(rid):
        return None
    host = _safe_segment(target_host)
    best: Path | None = None
    best_mtime = 0.0
    for folder in _response_dirs_for_host(host, root):
        path = folder / f"{rid}.json"
        if not path.is_file():
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= best_mtime:
            best_mtime = mtime
            best = path
    if not best:
        return None
    data = _read_json(best)
    if not data:
        return None
    data["_path"] = str(best)
    return data


def wait_response(
    target_host: str,
    request_id: str,
    *,
    timeout_sec: float = 120.0,
    poll_sec: float = 2.0,
    root: Path | None = None,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(5.0, float(timeout_sec))
    while time.monotonic() < deadline:
        resp = read_response(target_host, request_id, root=root)
        if resp is not None:
            return {"ok": True, "response": resp}
        time.sleep(max(0.5, float(poll_sec)))
    return {"ok": False, "error": "timeout waiting for RPC response", "request_id": request_id}


def _lan_ready_for(target_host: str, root: Path | None) -> tuple[Any, str, int] | None:
    """(fleet_link, secret, port) when the hub relay is up AND target is on the pilot list AND live on it."""
    try:
        base = root or hub_root()
        cfg = _lan_pilot_config()
        hosts = {str(h).casefold() for h in cfg.get("hosts") or []}
        if str(target_host or "").casefold() not in hosts or not _is_link_hub(base):
            return None
        hub = str(cfg.get("hub") or "")
        fleet_link = _fleet_link_mod()
        port = int(hub.rsplit(":", 1)[-1]) if ":" in hub else fleet_link.DEFAULT_PORT
        secret = _load_secret(base)
        st = fleet_link.link_status(secret=secret, port=port)
        pcs = st.get("pcs") or {}
        beat = pcs.get(str(target_host).strip().upper()) or {}
        if not st.get("ok") or not beat.get("_live"):
            return None
        return fleet_link, secret, port
    except Exception:  # noqa: BLE001
        return None


def lan_queue_open(target_host: str, root: Path | None = None) -> bool:
    """Ask the hub relay to open target's Command Center (watcher v4 polls for it). True when queued."""
    try:
        base = root or hub_root()
        cfg = _lan_pilot_config()
        hosts = {str(h).casefold() for h in cfg.get("hosts") or []}
        if str(target_host or "").casefold() not in hosts or not _is_link_hub(base):
            return False
        hub = str(cfg.get("hub") or "")
        fleet_link = _fleet_link_mod()
        port = int(hub.rsplit(":", 1)[-1]) if ":" in hub else fleet_link.DEFAULT_PORT
        r = fleet_link._http("POST", f"http://127.0.0.1:{port}/command", _load_secret(base),
                             {"host": target_host, "action": "open_cc", "params": {}})
        return bool(r.get("ok"))
    except Exception:  # noqa: BLE001
        return False


def fleet_rpc_call(
    target_host: str,
    action: str,
    params: dict[str, Any] | None = None,
    *,
    timeout_sec: float = 120.0,
    root: Path | None = None,
) -> dict[str, Any]:
    # LAN first when the PC is live on the office-network link (pilot). Once handed to the PC over the LAN, the
    # command is NOT re-sent through OneDrive - that could run it twice (e.g. a second start_job).
    lan = _lan_ready_for(target_host, root)
    if lan is not None:
        fleet_link, secret, port = lan
        try:
            r = fleet_link.link_call(target_host, action, params or {}, secret=secret, port=port,
                                     timeout_sec=max(5.0, min(float(timeout_sec), 120.0)))
        except Exception as exc:  # noqa: BLE001 - unknown whether it was queued: never re-send (no double runs)
            return {"ok": False, "error": f"LAN link error: {type(exc).__name__}: {exc}"[:300], "via": "lan"}
        rep_ = r.get("reply") or {}
        if r.get("ok"):
            return {"ok": True, "result": rep_.get("result"), "request_id": r.get("id"), "via": "lan",
                    "seconds": r.get("seconds")}
        if r.get("id"):
            # Queued on the relay already: report, never re-send through OneDrive (could run it twice).
            return {"ok": False, "error": rep_.get("error") or r.get("error") or "remote error",
                    "request_id": r.get("id"), "via": "lan", "response": rep_}
        # Never queued (relay down, refused, ...): fall through to the OneDrive route below.
        _LOG.info("fleet LAN link not used for %s %s: %s - using OneDrive", target_host, action, r.get("error"))
    sub = submit_request(target_host, action, params, root=root)
    if not sub.get("ok"):
        return sub
    waited = wait_response(
        target_host,
        str(sub["request_id"]),
        timeout_sec=timeout_sec,
        root=root,
    )
    if not waited.get("ok"):
        return waited
    resp = waited.get("response") or {}
    if resp.get("ok"):
        return {"ok": True, "result": resp.get("result"), "request_id": sub["request_id"]}
    return {
        "ok": False,
        "error": resp.get("error") or "remote error",
        "request_id": sub["request_id"],
        "response": resp,
    }


def _bot_declared_inputs(api: Any, bot_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """params entries the bot's manifest declares as inputs (csv_path excluded - resolved separately)."""
    entry = (getattr(api, "_bots", None) or {}).get(bot_id)
    manifest = getattr(entry, "manifest", None) or {}
    declared = {
        str(item.get("key"))
        for item in manifest.get("inputs") or []
        if isinstance(item, dict) and item.get("key")
    }
    declared.discard("csv_path")
    return {k: v for k, v in params.items() if k in declared}


def _handle_action(api: Any, action: str, params: dict[str, Any], root: Path) -> dict[str, Any]:
    if action == "ping":
        return {
            "ok": True,
            "result": {
                "hostname": _hostname(),
                "cc_version": cc_version(root),
                "pong_at": _now_iso(),
            },
        }
    if action == "get_run_detail":
        status = api.job_manager.status()
        return {
            "ok": True,
            "result": {
                "status": status,
                "cc_version": cc_version(root),
            },
        }
    if action == "get_memory_stats":
        return {"ok": True, "result": get_memory_stats()}
    if action == "stop_run":
        if not api.job_manager.is_running():
            return {"ok": True, "result": {"message": "no active job"}}
        return {"ok": True, "result": api.stop_run()}
    if action == "close_cc":
        # Close THIS PC only. This used to write shutdown.flag, but that file sits in
        # the OneDrive-shared folder, so it closed every Command Center on the share
        # and blocked relaunch until someone deleted it (2026-10-01).
        force = params.get("force") in (True, "true", "True", "1", 1)
        running = api.job_manager.is_running()
        if running and not force:
            busy = api.job_manager.status().get("bot_id") or "a bot"
            return {
                "ok": False,
                "error": f"busy: {busy} is running on {_hostname()} - send force to stop it and close",
            }
        # The heartbeat closes the window after this reply is written; the normal
        # close path stops any run, marks telemetry closed, then exits.
        api._close_requested = True
        return {"ok": True, "result": {"closing": _hostname(), "stopped_run": running}}
    if action == "open_cc":
        if _is_command_center_running():
            return {"ok": True, "result": {"message": "already running"}}
        exe = _command_center_exe(root)
        if not exe.is_file():
            return {"ok": False, "error": f"exe not found: {exe}"}
        try:
            subprocess.Popen(
                [str(exe)],
                cwd=str(exe.parent),
                close_fds=True,
            )
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "result": {"started": str(exe)}}
    if action == "start_job":
        allow = load_allowlist(root)
        bot_ids = set(allow.get("bot_ids") or [])
        bot_id = str(params.get("bot_id") or "").strip()
        if bot_ids and bot_id not in bot_ids:
            return {"ok": False, "error": f"bot not allowlisted: {bot_id}"}
        csv_path = _resolve_job_csv(str(params.get("csv_path") or "").strip(), root)
        if not csv_path or not _csv_path_allowed(csv_path, root):
            return {"ok": False, "error": "csv_path missing or not under approved roots"}
        if api.job_manager.is_running():
            return {"ok": False, "error": "job already running on this PC"}
        workers = int(params.get("worker_count") or params.get("workers") or 4)
        workers = max(1, min(workers, 12))
        job: dict[str, Any] = {
            "csv_path": csv_path,
            "worker_count": workers,
            "step_delay": float(params.get("step_delay") or 0),
            "headless": bool(params.get("headless", True)),
            "send_sms": bool(params.get("send_sms", False)),
            "send_email": bool(params.get("send_email", False)),
            "worker_mode": str(params.get("worker_mode") or "manual"),
        }
        # The bot's own declared inputs (e.g. privatecompany2_store, run_mode). Without these a
        # remote NEW CONVERSION / PCA run silently fell back to the default PrivateCompany2 store.
        for key, value in _bot_declared_inputs(api, bot_id, params).items():
            job.setdefault(key, value)
        if params.get("run_analysis") in (True, "true", "True", "1", 1):
            job["run_analysis"] = True
        if job.get("run_analysis") and "send_email" not in params:
            job["send_email"] = True
        result = api.start_run(bot_id, job)
        if result.get("ok"):
            return {"ok": True, "result": result}
        return {"ok": False, "error": "; ".join(result.get("errors") or ["start failed"])}
    return {"ok": False, "error": f"unhandled action: {action}"}


# ---- Fleet LAN link pilot (2026-11-13, docs/FLEET_LAN_LINK_PLAN.md) -------------------------------------------
# Off unless THIS PC is named in fleet_link_pilot.json "hosts". Then a background thread checks in with the hub over
# the office network every 5 s (signed both ways) and runs the hub's commands through _handle_action, exactly like a
# OneDrive request. The OneDrive path below keeps running either way. Never raises; one start per Command Center run.
_LAN_LINK: dict[str, Any] = {"tried": False, "client": None}


def _lan_pilot_config() -> dict[str, Any]:
    import os
    path = Path(os.environ.get("FLEET_LINK_PILOT") or (Path(__file__).resolve().parent / "fleet_link_pilot.json"))
    return _read_json(path) or {}


def _fleet_link_mod():
    try:
        import fleet_link
    except ImportError:
        from command_center import fleet_link  # type: ignore
    return fleet_link


def _is_link_hub(root: Path) -> bool:
    """The relay runs ONLY on the PC named as hub in the allowlist (HUB-PC). Hub-share PCs (Operator D, Operator B) sync
    the hub folder too and could look like the hub to is_hub_admin, so the hostname is what decides."""
    hubs = {str(h).casefold() for h in load_allowlist(root).get("hub_hostnames") or []}
    return _hostname().casefold() in hubs and is_hub_admin(root)


def _maybe_start_lan_link(api: Any, root: Path) -> None:
    if _LAN_LINK["tried"]:
        return
    _LAN_LINK["tried"] = True
    try:
        cfg = _lan_pilot_config()
        hosts = {str(h).casefold() for h in cfg.get("hosts") or []}
        hub = str(cfg.get("hub") or "").strip()
        if not hub or not hosts:
            return
        fleet_link = _fleet_link_mod()
        if _is_link_hub(root):
            if cfg.get("relay_on_hub", True):
                port = int(hub.rsplit(":", 1)[-1]) if ":" in hub else fleet_link.DEFAULT_PORT
                try:
                    server, _hub, _t = fleet_link.start_hub_server(_load_secret(root), port=port)
                    _LAN_LINK["server"] = server
                    _LAN_LINK["hub"] = _hub          # read in-process by lan_snapshot() for the Computers tab
                    _LOG.info("fleet LAN relay started on port %s", port)
                except OSError:
                    _LOG.info("fleet LAN relay not started here - port %s already in use (standalone relay?)", port)
            return
        if _hostname().casefold() not in hosts:
            return
        import threading
        client = fleet_link.for_command_center(api, f"http://{hub}", root=root)
        stop = threading.Event()
        threading.Thread(target=client.run_forever, args=(stop,), name="fleet-link-client", daemon=True).start()
        _LAN_LINK.update(client=client, stop=stop)
        _LOG.info("fleet LAN link started for %s -> %s", _hostname(), hub)
    except Exception:  # noqa: BLE001 - the LAN link must never break Command Center
        _LOG.debug("fleet LAN link start failed", exc_info=True)


def lan_snapshot() -> dict[str, Any]:
    """Hub: what the office-network relay running in THIS Command Center knows about each PC ({} if none).

    In-process, no network call. Keys are hostnames; values are the PC's last beat plus _ip / _age_sec / _live."""
    hub = _LAN_LINK.get("hub")
    if hub is None:
        return {}
    try:
        return hub.status()
    except Exception:  # noqa: BLE001
        return {}


def poll_and_handle(api: Any, *, root: Path | None = None, limit: int = 3) -> None:
    """Process pending requests in local inbox. Never raises."""
    base = root or hub_root()
    _maybe_start_lan_link(api, base)
    inbox = _local_inbox(base)
    if not inbox.is_dir():
        return
    try:
        files = sorted(inbox.glob("*.json"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return
    handled = 0
    local_host = _safe_segment(_hostname())
    for path in files:
        if handled >= limit:
            break
        if path.name.endswith(_PROCESSED_SUFFIX):
            continue
        req = _read_json(path)
        if not req:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        req_id = str(req.get("id") or path.stem)
        err = _auth_request(req, base)
        action = str(req.get("action") or "")
        # Requests never expired: on 2026-09-30 a PC that had been offline for
        # five days replayed nine queued start_job commands from a 9/25 test.
        # The hub stops waiting after ~2-3 min, so anything this old is not wanted.
        if not err and action in CONTROL_ACTIONS:
            age = _request_age_sec(req, path)
            if age is not None and age > CONTROL_MAX_AGE_SEC:
                err = (
                    f"expired: {action} was sent {int(age // 60)} min ago "
                    f"(limit {CONTROL_MAX_AGE_SEC // 60} min) - not executed"
                )
        params = req.get("params") if isinstance(req.get("params"), dict) else {}
        if err:
            result = {"ok": False, "error": err, "id": req_id, "action": action}
        else:
            try:
                result_body = _handle_action(api, action, params, base)
            except Exception as exc:  # noqa: BLE001
                result_body = {"ok": False, "error": str(exc)}
            result = {
                "id": req_id,
                "action": action,
                "hostname": _hostname(),
                "handled_at": _now_iso(),
                **result_body,
            }
        resp_text = json.dumps(result, indent=2) + "\n"
        for folder in _response_dirs_for_host(local_host, base):
            try:
                _atomic_write(folder / f"{req_id}.json", resp_text)
            except OSError:
                _LOG.debug("response write failed: %s", folder, exc_info=True)
        _append_control_log(
            {
                "ts": _now_iso(),
                "request_id": req_id,
                "action": action,
                "requested_by": req.get("requested_by"),
                "ok": result.get("ok"),
                "error": result.get("error"),
            },
            base,
        )
        try:
            path.rename(path.with_suffix(path.suffix + _PROCESSED_SUFFIX))
        except OSError:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        handled += 1
