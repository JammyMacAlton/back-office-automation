"""One owner per day for the weekday PC2 Cron Chain, shared by both PCs, plus the 5:20 standby (2026-12-02, Owner item 3).

Owner (12/02 11:28 "yes"; 12:02 answers): one PC owns the chain for the day and the other takes over automatically only
when the owner never started (12/01: Ops Lead's PC sat at the sign-in screen and the chain was started on Owner's PC by hand).
"Standby never takes over a run that has already started."

  owner file   <shared _control>\\owner_<YYYY-MM-DD>_chain.json   (C:\\PC2 Workbook\\_control on Owner's PC,
               \\\\HUB-PC\\PC2Workbook\\_control on Ops Lead's - next to the shared Test PC2, same folder as shared_sends)
               {pc, run_id, claimed_at, heartbeat_at, result, finished_at}
  claim        a LIVE main chain claims the day at the very start of run_main (before the Clark Kent / Notes wait and the
               daily lock): create-if-absent (atomic on SMB). The same PC again (a resume) keeps it; another PC's claim
               = this run does nothing (NotOwner, no failure email). Can't reach the folder = OwnerUnknown (the run stops,
               like it would for an unreachable Test PC2).
  heartbeat    rewritten every HEARTBEAT_S while the run lives; the result is written when it ends.
  standby      chain.py --standby (task 'PC2 Cron Chain Standby', Owner's PC, weekdays 5:20, installed OFF):
               decide_standby() - today claimed by anyone = exit (an owner gone quiet = alert only, never a takeover);
               another PC shows today's chain in its mirrored state (e.g. older code that does not claim) = exit;
               the other PC's link quiet for PEER_QUIET_S+ = run here; its link fresh and its chain alive = wait;
               fresh but no chain = wait until STANDBY_UNTIL, then run here."""
from __future__ import annotations

import json
import os
import socket
import threading
from datetime import datetime, time as dtime
from pathlib import Path

HEARTBEAT_S = 60
OWNER_QUIET_S = 15 * 60           # an owner whose heartbeat is older than this is "gone quiet" (alert only)
PEER_QUIET_S = 5 * 60             # the other PC's PC2 Link silent this long at 5:20 = it is down / at the sign-in screen
STANDBY_WAIT_S = 120
STANDBY_UNTIL = dtime(5, 35)


class NotOwner(RuntimeError):
    """Another PC owns today's chain. This run does nothing."""

    def __init__(self, msg: str, owner: dict | None = None):
        super().__init__(msg)
        self.owner = owner or {}


class OwnerUnknown(RuntimeError):
    """The shared owner file could not be read or written."""


def owner_path(cdir: Path, day, kind: str = "chain") -> Path:
    return Path(cdir) / f"owner_{day:%Y-%m-%d}_{kind}.json"


def _host() -> str:
    return (os.environ.get("COMPUTERNAME") or socket.gethostname()).upper()


def _write(p: Path, data: dict) -> None:
    tmp = p.with_name(f".{p.name}.tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def read_owner(cdir: Path | None, day, kind: str = "chain") -> dict | None:
    if cdir is None:
        raise OwnerUnknown("this PC's config.json has no workbook_local_path, so the shared owner file cannot be found")
    p = owner_path(cdir, day, kind)
    try:
        if not Path(cdir).is_dir():
            Path(cdir).mkdir(parents=True, exist_ok=True)
        if not p.exists():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"pc": "?", "unreadable": True}
    except ValueError:
        return {"pc": "?", "unreadable": True}
    except OSError as exc:
        raise OwnerUnknown(f"cannot reach the shared owner file {p} ({exc})") from exc


def describe(o: dict, now: datetime | None = None) -> str:
    now = now or datetime.now()
    hb = o.get("heartbeat_at")
    age = ""
    try:
        age = f", heartbeat {int((now - datetime.fromisoformat(hb)).total_seconds())} s ago" if hb else ""
    except ValueError:
        pass
    res = f", result {o['result']}" if o.get("result") else ""
    return f"{o.get('pc') or '?'} (run {o.get('run_id') or '?'}{age}{res})"


def claim(cdir: Path | None, day, run_id: str, kind: str = "chain", now: datetime | None = None,
          take_over: bool = False) -> dict:
    """Claim today's chain for THIS PC, or raise NotOwner / OwnerUnknown. Returns the owner record.
    take_over=True (chain.py: only Owner's own --override-lock) moves another PC's claim to this PC and records it."""
    now = now or datetime.now()
    if cdir is None:
        raise OwnerUnknown("this PC's config.json has no workbook_local_path, so the shared owner file cannot be found")
    p = owner_path(cdir, day, kind)
    me = _host()
    rec = {"pc": me, "run_id": run_id, "claimed_at": now.isoformat(timespec="seconds"),
           "heartbeat_at": now.isoformat(timespec="seconds"), "result": None}
    try:
        Path(cdir).mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, indent=1))
        return rec
    except FileExistsError:
        pass
    except OSError as exc:
        raise OwnerUnknown(f"cannot write the shared owner file {p} ({exc})") from exc
    cur = read_owner(cdir, day, kind) or {}
    if take_over and (cur.get("unreadable") or str(cur.get("pc") or "").upper() != me):
        rec["taken_over_from"] = {k: v for k, v in cur.items() if k != "taken_over_from"}
        try:
            _write(p, rec)
        except OSError as exc:
            raise OwnerUnknown(f"cannot update the shared owner file {p} ({exc})") from exc
        return rec
    if cur.get("unreadable"):
        raise NotOwner(f"today's owner file {p.name} exists but cannot be read - not starting, to be safe", cur)
    if str(cur.get("pc") or "").upper() != me:
        raise NotOwner(f"today's PC2 Cron Chain belongs to {describe(cur, now)} - this PC does not run it", cur)
    cur.setdefault("runs", []).append({"run_id": cur.get("run_id"), "result": cur.get("result")})
    cur.update(run_id=run_id, heartbeat_at=now.isoformat(timespec="seconds"), result=None, resumed_at=now.isoformat(timespec="seconds"))
    try:
        _write(p, cur)
    except OSError as exc:
        raise OwnerUnknown(f"cannot update the shared owner file {p} ({exc})") from exc
    return cur


def beat(cdir: Path, day, run_id: str, kind: str = "chain", result: str | None = None) -> bool:
    """Heartbeat (and, with result, the end). Only touches a record this PC + run owns. Never raises."""
    try:
        p = owner_path(cdir, day, kind)
        cur = json.loads(p.read_text(encoding="utf-8"))
        if str(cur.get("pc") or "").upper() != _host() or cur.get("run_id") != run_id:
            return False
        now = datetime.now().isoformat(timespec="seconds")
        cur["heartbeat_at"] = now
        if result is not None:
            cur.update(result=result, finished_at=now)
        _write(p, cur)
        return True
    except Exception:  # noqa: BLE001
        return False


class Heartbeat:
    """A daemon thread that beats every HEARTBEAT_S until stop(result)."""

    def __init__(self, cdir: Path, day, run_id: str, kind: str = "chain", every: float = HEARTBEAT_S):
        self.cdir, self.day, self.run_id, self.kind, self.every = cdir, day, run_id, kind, every
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True, name="chain-owner-heartbeat")

    def start(self) -> "Heartbeat":
        self._t.start()
        return self

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            beat(self.cdir, self.day, self.run_id, self.kind)

    def stop(self, result: str | None = None) -> None:
        self._stop.set()
        beat(self.cdir, self.day, self.run_id, self.kind, result=result)


LINK_MIRROR_ROOT = Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "PC2Link" / "mirror"


def peers_today(day, mirror_root: Path | None = None, now_ts: float | None = None) -> list[dict]:
    """Every other PC in the PC2 Link mirror: {host, label, age_s (link report age), alive (its chain process), chain_today
    (its mirrored state shows today's chain: a daily lock or a running lock for today)}. Read-only."""
    import time as _t
    root = Path(mirror_root or LINK_MIRROR_ROOT)
    now_ts = _t.time() if now_ts is None else now_ts
    out = []
    try:
        hosts = sorted(h for h in root.iterdir() if h.is_dir())
    except OSError:
        return out
    for h in hosts:
        state = h / "PC2 Cron Chain" / "state"
        if not state.is_dir():
            continue
        try:
            meta = json.loads((h / "_link.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        try:
            sent = float(meta.get("sent_at") or 0)
        except (TypeError, ValueError):
            sent = 0.0
        today = (state / f"daily_lock_{day:%Y-%m-%d}_chain.json").exists()
        if not today:
            try:
                info = json.loads((state / "chain.running").read_text(encoding="utf-8"))
                today = str(info.get("run_id") or "").startswith(f"{day:%Y%m%d}")
            except (OSError, ValueError):
                pass
        out.append({"host": h.name, "label": str(meta.get("label") or h.name), "age_s": (now_ts - sent) if sent else None,
                    "alive": meta.get("alive") is True, "chain_today": today})
    return out


def decide_standby(owner: dict | None, peers: list[dict], now: datetime, until: dtime = STANDBY_UNTIL) -> tuple[str, str]:
    """('exit' | 'wait' | 'run' | 'alert', why). peers = [{label, age_s, alive, chain_today}] from the PC2 Link mirror."""
    if owner:
        hb = owner.get("heartbeat_at")
        quiet = None
        try:
            quiet = (now - datetime.fromisoformat(hb)).total_seconds() if hb else None
        except ValueError:
            pass
        if not owner.get("result") and quiet is not None and quiet > OWNER_QUIET_S:
            return "alert", (f"today's chain belongs to {describe(owner, now)} and has gone quiet - NOT taking over (it may "
                             "already have charged cards); check that PC")
        return "exit", f"today's chain belongs to {describe(owner, now)}"
    for p in peers:
        if p.get("chain_today"):
            return "exit", (f"{p['label']} shows today's chain in its own state (no owner claim - older code?) - "
                            "not starting a second one")
    quiet = [p for p in peers if p.get("age_s") is None or p["age_s"] > PEER_QUIET_S]
    fresh = [p for p in peers if p not in quiet]
    if any(p.get("alive") for p in fresh):
        if now.time() < until:
            return "wait", f"{', '.join(p['label'] for p in fresh)} is reporting a chain process - waiting for its claim"
        return "alert", (f"{', '.join(p['label'] for p in fresh)} reports a chain process but never claimed today by "
                         f"{until:%H:%M} - NOT starting a second one; check it")
    if fresh and now.time() < until:
        return "wait", (f"{', '.join(p['label'] for p in fresh)} is up but has not started today's chain yet - waiting until "
                        f"{until:%H:%M}")
    if quiet:
        return "run", (f"nobody claimed today's chain and {', '.join(p['label'] for p in quiet)} has not reported for "
                       f"{int(max((p.get('age_s') or 0) for p in quiet) // 60)}+ min - running it on this PC")
    if fresh:
        return "run", (f"nobody claimed today's chain and {', '.join(p['label'] for p in fresh)} did not start it by "
                       f"{until:%H:%M} - running it on this PC")
    return "run", "nobody claimed today's chain and no other PC is visible - running it on this PC"
