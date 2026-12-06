"""Hub-side fleet controls for the Computers tab: open signals and remote jobs.

Open signals are files the per-PC watcher (`_internal/dev/watch_shutdown.ps1`) polls:
  open.flag              every PC on that channel starts Command Center if it is closed
  open_<HOSTNAME>.flag   only that PC does (watcher v3+)
Both channels get them: the hub's dist folder (PCs on the hub share) and the Data
Shared Drive's dist folder (everyone else).

Remote jobs run `_internal/dev/fleet_shard.py run` in the background. The CSV is
picked on the hub; fleet_shard copies each PC's part into the Jobs folder that PC
syncs, starts it over the Fleet RPC bus, waits, and merges the results onto the
hub's Desktop. Progress is a JSON status file this module reads back.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import threading
from datetime import datetime

try:
    from publish_sync import (
        REMOTE_OFFLINE_AFTER_SEC,
        SHARED_DEST,
        _age_seconds,
        _is_fleet_conflict_filename,
        bundle_build_id,
        collect_bot_versions,
        dest_exe_dir,
        get_publish_status,
        install_root,
        read_json,
        start_publish,
        this_copy_fleet_dir,
    )
except ImportError:  # pragma: no cover - package import path
    from command_center.publish_sync import (  # type: ignore
        REMOTE_OFFLINE_AFTER_SEC,
        SHARED_DEST,
        _age_seconds,
        _is_fleet_conflict_filename,
        bundle_build_id,
        collect_bot_versions,
        dest_exe_dir,
        get_publish_status,
        install_root,
        read_json,
        start_publish,
        this_copy_fleet_dir,
    )

_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")
_STATUS_TAIL_LINES = 30


def _token(label: str) -> str:
    return f"{label}_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}"


def signal_dirs(hub_root: Path) -> list[Path]:
    """The two dist folders whose watchers act on open/close flags."""
    dirs: list[Path] = []
    hub_dist = install_root(hub_root) / "dist" / "Command Center"
    if hub_dist.is_dir():
        dirs.append(hub_dist)
    if SHARED_DEST.exists():
        shared = dest_exe_dir(SHARED_DEST)
        if shared.is_dir() and str(shared).casefold() != str(hub_dist).casefold():
            dirs.append(shared)
    return dirs


def open_all(hub_root: Path) -> dict[str, Any]:
    """Every closed Command Center on both channels opens (running ones are left alone)."""
    written: list[str] = []
    for d in signal_dirs(hub_root):
        # A leftover stop flag would close each PC again the moment it opens.
        (d / "shutdown.flag").unlink(missing_ok=True)
        (d / "open.flag").write_text(_token("open_all") + "\r\n", encoding="utf-8")
        written.append(str(d))
    if not written:
        return {"ok": False, "error": "No dist folder found to signal."}
    return {"ok": True, "channels": written}


def open_pc(hub_root: Path, hostname: str) -> dict[str, Any]:
    """Only `hostname` opens. Needs that PC's watcher to be v3 (any launch after this update)."""
    host = str(hostname or "").strip()
    if not _HOST_RE.match(host):
        return {"ok": False, "error": f"Not a valid computer name: {host!r}"}
    written: list[str] = []
    blocked = False
    for d in signal_dirs(hub_root):
        (d / f"open_{host}.flag").write_text(_token(f"open_{host}") + "\r\n", encoding="utf-8")
        written.append(str(d))
        blocked = blocked or (d / "shutdown.flag").is_file()
    if not written:
        return {"ok": False, "error": "No dist folder found to signal."}
    out: dict[str, Any] = {"ok": True, "hostname": host, "channels": written}
    # Fleet LAN link pilot: also ask over the office network (watcher v4 on that PC opens it within seconds).
    try:
        try:
            from fleet_rpc import lan_queue_open
        except ImportError:
            from command_center.fleet_rpc import lan_queue_open  # type: ignore
        out["lan"] = lan_queue_open(host, hub_root)
    except Exception:  # noqa: BLE001
        out["lan"] = False
    if blocked:
        out["warning"] = "Stop all is still on, so it will close again - press Allow launches first."
    return out


# ---------------------------------------------------------------- remote jobs


def find_python() -> str | None:
    """A real Python install (the frozen exe has no interpreter of its own)."""
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    for ver in ("Python312", "Python314", "Python313", "Python311"):
        exe = local / "Programs" / "Python" / ver / "python.exe"
        if exe.is_file():
            return str(exe)
    found = shutil.which("python")
    if found and "windowsapps" not in found.casefold():
        return found
    return None


def _bool(value: Any) -> bool:
    return value is True or str(value).strip().casefold() in ("1", "true", "yes", "on")


def build_command(python: str, script: Path, spec: dict, status_file: Path) -> list[str]:
    """argv for `fleet_shard.py run`. Raises ValueError on a bad spec."""
    bot_id = str(spec.get("bot_id") or "").strip()
    csv_path = str(spec.get("csv_path") or "").strip()
    hosts = spec.get("hosts") or []
    if not bot_id:
        raise ValueError("Pick a bot.")
    if not csv_path or not Path(csv_path).is_file():
        raise ValueError("Pick the CSV on this computer.")
    pairs: list[str] = []
    for h in hosts:
        name = str((h or {}).get("hostname") or "").strip()
        workers = int((h or {}).get("workers") or 0)
        if not _HOST_RE.match(name):
            raise ValueError(f"Not a valid computer name: {name!r}")
        if not 1 <= workers <= 12:
            raise ValueError(f"{name}: workers must be 1-12")
        pairs.append(f"{name}={workers}")
    if not pairs:
        raise ValueError("Pick at least one computer.")
    argv = [
        python, str(script), "--bot-id", bot_id, "run", csv_path,
        "--hosts", ",".join(pairs), "--status-file", str(status_file), "--poll", "20",
    ]
    if _bool(spec.get("force")):
        argv.append("--force")
    if not _bool(spec.get("headed", True)):
        argv.append("--headless")
    for key, value in (spec.get("inputs") or {}).items():
        key = str(key).strip()
        if not key or key in ("csv_path", "worker_count") or "=" in key:
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        argv += ["--set", f"{key}={value}"]
    return argv


class FleetJobRunner:
    """One remote job at a time, run by fleet_shard.py in a hidden background process."""

    def __init__(self, hub_root: Path) -> None:
        self.hub_root = hub_root
        self._proc: subprocess.Popen | None = None
        self._status_file: Path | None = None
        self._log_file: Path | None = None
        self._spec: dict = {}

    def _paths(self) -> tuple[Path, Path]:
        inst = install_root(self.hub_root)
        return inst / "_internal" / "dev" / "fleet_shard.py", inst / "dist" / "Command Center" / "Fleet" / "Jobs" / "_ui"

    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self, spec: dict) -> dict[str, Any]:
        if self.running():
            return {"ok": False, "error": "A remote job is already running - wait for it or cancel it."}
        script, ui_dir = self._paths()
        if not script.is_file():
            return {"ok": False, "error": f"fleet_shard.py not found at {script}"}
        python = find_python()
        if not python:
            return {"ok": False, "error": "Python is not installed on this computer."}
        stamp = time.strftime("%Y%m%d_%H%M%S")
        ui_dir.mkdir(parents=True, exist_ok=True)
        status_file = ui_dir / f"{stamp}.json"
        log_file = ui_dir / f"{stamp}.log"
        try:
            argv = build_command(python, script, spec, status_file)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with open(log_file, "w", encoding="utf-8") as log:
            self._proc = subprocess.Popen(
                argv,
                cwd=str(script.parent),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
        self._status_file, self._log_file, self._spec = status_file, log_file, dict(spec)
        return {"ok": True, "status_file": str(status_file)}

    def status(self) -> dict[str, Any]:
        if self._status_file is None:
            return {"ok": True, "active": False}
        data: dict[str, Any] = {}
        try:
            data = json.loads(self._status_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {"phase": "starting", "message": "Starting…"}
        tail: list[str] = []
        try:
            tail = self._log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-_STATUS_TAIL_LINES:]
        except (OSError, AttributeError):
            pass
        alive = self.running()
        phase = str(data.get("phase") or "")
        if not alive and phase not in ("done", "failed", "cancelled"):
            # Exited without a final status (crash) - surface the log instead of spinning.
            data["phase"] = "failed"
            data["message"] = data.get("message") or "The job stopped unexpectedly - see the log."
        return {
            "ok": True,
            "active": alive,
            "bot_id": self._spec.get("bot_id"),
            "csv_path": self._spec.get("csv_path"),
            **data,
            "log_tail": tail,
        }

    def cancel(self) -> dict[str, Any]:
        """Stops the hub-side job (no more waiting/merging). Bots already running on
        other PCs keep going - stop those per computer."""
        if not self.running():
            return {"ok": False, "error": "No remote job is running."}
        self._proc.terminate()
        try:
            data = json.loads(self._status_file.read_text(encoding="utf-8")) if self._status_file else {}
        except (OSError, ValueError):
            data = {}
        data.update(phase="cancelled", message="Cancelled on this computer - bots already started keep running.")
        if self._status_file:
            self._status_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return {"ok": True}


# ---------------------------------------------------------------- update all computers

# Builds before 53299a2c1900 (2026-10-01 21:50 UTC) handled close_cc by writing the
# shared shutdown.flag - that closes EVERY PC on the channel. Never close those remotely.
ONE_PC_CLOSE_SINCE_UTC = "2026-10-01T21:50:00+00:00"
BUSY_STATES = frozenset({"running", "finishing", "stopping"})


def read_fleet_beats(hub_root: Path) -> dict[str, dict]:
    """Newest heartbeat per PC (key: lower-case hostname), across both channels."""
    inst = install_root(hub_root)
    folders = [this_copy_fleet_dir(hub_root), inst / "dist" / "Command Center" / "Fleet"]
    if SHARED_DEST.exists():
        folders += [dest_exe_dir(SHARED_DEST) / "Fleet", SHARED_DEST / "Fleet"]
    best: dict[str, dict] = {}
    seen: set[str] = set()
    for folder in folders:
        key = str(folder).casefold()
        if key in seen or not folder.is_dir():
            continue
        seen.add(key)
        for path in folder.glob("*.json"):
            if _is_fleet_conflict_filename(path.stem):
                continue
            data = read_json(path)
            host = str(data.get("hostname") or "").strip()
            age = _age_seconds(str(data.get("seen_at") or ""))
            if not host or age is None:
                continue
            data["_age_sec"] = age
            prev = best.get(host.casefold())
            if prev is None or age < float(prev.get("_age_sec", 1e18)):
                best[host.casefold()] = data
    return best


def behind_reasons(beat: dict, target_build: str, hub_versions: dict[str, str]) -> list[str]:
    """Why this PC is not on the latest code. Empty list = up to date."""
    reasons: list[str] = []
    build = str(beat.get("build_id") or "")
    if target_build and build and build != target_build:
        reasons.append("older Command Center")
    theirs = beat.get("bot_versions") or {}
    stale = sorted(b for b, v in hub_versions.items() if b in theirs and str(theirs[b]) != str(v))
    if stale:
        more = "..." if len(stale) > 4 else ""
        reasons.append(f"{len(stale)} older bot(s): {', '.join(stale[:4])}{more}")
    return reasons


def can_close_one_pc(beat: dict) -> bool:
    try:
        built = datetime.fromisoformat(str(beat.get("build_utc") or "").replace("Z", "+00:00"))
        return built >= datetime.fromisoformat(ONE_PC_CLOSE_SINCE_UTC)
    except ValueError:
        return False


class FleetUpdater:
    """Bring every computer onto the latest published code, one PC at a time.

    Open Command Centers only load bots and the exe at startup, so after a publish an
    open PC keeps old code until it restarts. This publishes first if needed, then
    closes and reopens each idle PC that is behind, waits out running bots, and opens
    closed PCs. Never forces a close and never uses the shared stop flag.
    """

    def __init__(
        self,
        hub_root: Path,
        *,
        read_beats=None,
        rpc=None,
        open_pc_fn=None,
        publish_needed=None,
        publish=None,
        target_build=None,
        hub_versions=None,
        local_host: str | None = None,
        sleep=time.sleep,
        clock=time.time,
        close_settle_sec: float = 30.0,
        open_timeout_sec: float = 300.0,
        poll_sec: float = 10.0,
        wait_for_runs_sec: float = 4 * 3600.0,
    ) -> None:
        import socket

        self.hub_root = hub_root
        self._read_beats = read_beats or (lambda: read_fleet_beats(hub_root))
        self._rpc = rpc
        self._open_pc = open_pc_fn or (lambda host: open_pc(hub_root, host))
        self._publish_needed = publish_needed or self._default_publish_needed
        self._publish = publish or self._default_publish
        self._target_build = target_build or (
            lambda: bundle_build_id(install_root(hub_root) / "dist" / "Command Center")
        )
        self._hub_versions = hub_versions or (
            lambda: {k: str(v.get("version") or "") for k, v in collect_bot_versions(hub_root).items()}
        )
        self._local = (local_host or socket.gethostname()).casefold()
        self._sleep, self._clock = sleep, clock
        self.close_settle_sec = close_settle_sec
        self.open_timeout_sec = open_timeout_sec
        self.poll_sec = poll_sec
        self.wait_for_runs_sec = wait_for_runs_sec
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {"active": False}

    # -- defaults (real fleet) -------------------------------------------------

    def _default_publish_needed(self) -> bool:
        return bool(get_publish_status(self.hub_root).get("hub_dirty"))

    def _default_publish(self) -> str:
        res = start_publish("shared", root=self.hub_root)
        if not res.get("ok"):
            return str(res.get("error") or "publish failed")
        deadline = self._clock() + 30 * 60
        while self._clock() < deadline and not self._cancel.is_set():
            self._sleep(5)
            if not get_publish_status(self.hub_root).get("publishing"):
                return ""
        return "publish did not finish in 30 min"

    def _rpc_call(self, host: str, action: str, params: dict) -> dict:
        if self._rpc is not None:
            return self._rpc(host, action, params)
        try:
            from fleet_rpc import fleet_rpc_call
        except ImportError:  # pragma: no cover
            from command_center.fleet_rpc import fleet_rpc_call  # type: ignore
        return fleet_rpc_call(host, action, params, timeout_sec=120.0, root=self.hub_root)

    # -- public ------------------------------------------------------------------

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, hosts: list[str] | None = None, publish_first: bool = True) -> dict[str, Any]:
        if self.running():
            return {"ok": False, "error": "An update is already running."}
        self._cancel.clear()
        with self._lock:
            self._state = {"active": True, "phase": "starting", "message": "Starting...", "pcs": {}}
        self._thread = threading.Thread(
            target=self._run, args=([h for h in (hosts or []) if h], publish_first), daemon=True
        )
        self._thread.start()
        return {"ok": True}

    def cancel(self) -> dict[str, Any]:
        if not self.running():
            return {"ok": False, "error": "No update is running."}
        self._cancel.set()
        return {"ok": True}

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._state)
            pcs = st.get("pcs") or {}
            st["pcs"] = [dict(v, hostname=k) for k, v in sorted(pcs.items())]
        st["active"] = self.running()
        st.setdefault("ok", True)
        return st

    # -- internals -------------------------------------------------------------

    def _set(self, **fields) -> None:
        with self._lock:
            self._state.update(fields)

    def _pc(self, host: str, state: str, detail: str = "") -> None:
        with self._lock:
            self._state.setdefault("pcs", {})[host] = {"state": state, "detail": detail}

    @staticmethod
    def _fresh_open(beat: dict | None) -> bool:
        return (
            bool(beat)
            and beat.get("cc_open") is not False
            and float(beat.get("_age_sec", 1e18)) <= REMOTE_OFFLINE_AFTER_SEC
        )

    def _wait_for_new_beat(self, host: str, since: float) -> dict | None:
        """First heartbeat from `host` written after `since` with Command Center open."""
        deadline = self._clock() + self.open_timeout_sec
        while self._clock() < deadline and not self._cancel.is_set():
            beat = self._read_beats().get(host.casefold())
            if beat and beat.get("cc_open") is not False:
                written = self._clock() - float(beat.get("_age_sec", 1e18))
                if written > since:
                    return beat
            self._sleep(self.poll_sec)
        return None

    def _bring_up(self, host: str, target: str, versions: dict[str, str]) -> None:
        """Send the open signal, wait for the PC, and record whether it is now current."""
        sent = self._clock()
        res = self._open_pc(host)
        if not res.get("ok"):
            self._pc(host, "failed", str(res.get("error") or "open signal failed"))
            return
        self._pc(host, "opening", "Waiting for it to open (OneDrive can take a minute)")
        beat = self._wait_for_new_beat(host, sent)
        if beat is None and not self._cancel.is_set():
            self._open_pc(host)  # one retry with a fresh request
            beat = self._wait_for_new_beat(host, sent)
        if beat is None:
            self._pc(host, "no response", "Did not open - the PC may be off or OneDrive is behind")
            return
        still = behind_reasons(beat, target, versions)
        if still:
            self._pc(host, "still behind",
                     "Opened, but still on " + "; ".join(still) + " - OneDrive may still be syncing")
        else:
            self._pc(host, "updated", "Up to date")

    def _update_one(self, host: str, beat: dict | None, target: str, versions: dict[str, str]) -> bool:
        """Handle one PC. Returns True when finished with it, False to retry later (busy)."""
        if not self._fresh_open(beat):
            self._bring_up(host, target, versions)
            return True
        reasons = behind_reasons(beat, target, versions)
        if not reasons:
            self._pc(host, "up to date", "Up to date")
            return True
        if str(beat.get("run_state") or "idle") in BUSY_STATES:
            self._pc(host, "waiting", "Running a bot - updates when the run finishes")
            return False
        if not can_close_one_pc(beat):
            self._pc(host, "manual",
                     "Old Command Center can't be closed remotely - close and reopen it by hand once")
            return True
        self._pc(host, "closing", "Closing to load " + "; ".join(reasons))
        res = self._rpc_call(host, "close_cc", {})
        if not res.get("ok"):
            err = str(res.get("error") or "")
            if err.startswith("busy"):
                self._pc(host, "waiting", "Started a run - updates when it finishes")
                return False
            self._pc(host, "no response", f"Close was not answered ({err or 'no reply'})")
            return True
        # Let it fully exit: the watcher only starts Command Center when none is running.
        self._sleep(self.close_settle_sec)
        self._bring_up(host, target, versions)
        return True

    def _run(self, hosts: list[str], publish_first: bool) -> None:
        try:
            if publish_first and self._publish_needed():
                self._set(phase="publishing", message="Publishing your latest changes first")
                err = self._publish()
                if err:
                    self._set(phase="failed", message=f"Publish failed: {err}")
                    return
            self._set(phase="updating", message="Updating computers one at a time")
            target = self._target_build()
            versions = self._hub_versions()
            beats = self._read_beats()
            wanted = [h.casefold() for h in hosts] if hosts else sorted(beats)
            names = {k: str((beats.get(k) or {}).get("hostname") or k.upper()) for k in wanted}
            queue: list[str] = []
            for key in wanted:
                if key == self._local:
                    why = behind_reasons(beats.get(key) or {}, target, versions)
                    self._pc(names[key], "this pc" if why else "up to date",
                             "This computer - press Restart to load the latest" if why else "Up to date")
                    continue
                queue.append(key)
                self._pc(names[key], "queued", "")
            give_up = self._clock() + self.wait_for_runs_sec
            while queue and not self._cancel.is_set():
                waiting: list[str] = []
                beats = self._read_beats()
                for key in queue:
                    if self._cancel.is_set():
                        break
                    if not self._update_one(names[key], beats.get(key), target, versions):
                        waiting.append(key)
                queue = waiting
                if queue:
                    if self._clock() >= give_up:
                        for key in queue:
                            self._pc(names[key], "gave up", "Still running a bot after 4 hours - update it later")
                        break
                    self._sleep(max(self.poll_sec, 20.0))
            if self._cancel.is_set():
                self._set(phase="cancelled", message="Cancelled - computers already restarted stay updated")
                return
            self._set(phase="done", message="Update finished")
        except Exception as exc:  # noqa: BLE001 - surface, never kill the app
            self._set(phase="failed", message=f"Update stopped: {exc}")
