"""Fleet LAN link - live status and commands over the office network (docs/FLEET_LAN_LINK_PLAN.md).

Built 2026-11-13 (Owner: "lets start working on this" / "make sure its secure from any outside sources"). Stage 1-2 of
the plan: this module + tests, and a standalone hub relay (_internal/dev/fleet_link_hub.py). Nothing here is wired
into app.py yet, so no exe rebuild and no coworker PC is affected until a later, separate step.

Shape (the hub PC is the relay - only the hub needs a firewall opening):

    coworker PC  --- every 5 s --->  hub (port 47820, office network 192.0.2.0/24 only)
      POST /beat   {host, beat}          -> keeps the latest beat per PC; answers with that PC's queued commands
      POST /reply  {host, id, result}    -> stores the result of a command
    hub tools (this PC only, loopback):
      POST /command {host, action, params} -> queues a command, returns its id
      GET  /reply?id=...                   -> the result once the PC answered
      GET  /status                         -> every PC's latest beat + age in seconds
    watcher (Command Center closed):
      GET  /open?host=...                  -> {"open": true} once when the hub queued an open for that PC

Security (no outside access):
- The secret NEVER travels on the network. Every request AND every response is signed with HMAC-SHA256 over
  method, path, timestamp, one-time nonce and body, using the fleet secret (command_center/fleet_rpc_secret.txt).
  Requests older/newer than 30 s or with a nonce already seen are refused (no replay). A PC ignores any answer
  whose signature is wrong, so a fake "hub" on the network cannot hand it commands.
- The relay only accepts connections from the office network (192.0.2.0/24) and the hub PC itself, whatever network
  adapter they arrive on. The firewall rule (ADMIN - ALLOW FLEET LINK.bat) limits the port the same way.
- Queuing commands and reading status are accepted from the hub PC itself only (loopback), never from the network.
- The relay never runs anything. Each PC runs commands through fleet_rpc's own checks (_auth_request: hub
  allowlist + secret + known action; CONTROL_MAX_AGE_SEC expiry) and fleet_rpc._handle_action, exactly like the
  OneDrive path. Each command id is handled once per PC (no double runs if LAN and OneDrive both deliver it).
- Every command and reply is written to an audit log on the hub PC (no secrets), outside OneDrive:
  %LOCALAPPDATA%\\FleetLink\\audit.jsonl.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

_LOG = logging.getLogger(__name__)

DEFAULT_PORT = 47820
CLIENT_TIMEOUT_SEC = 2.0
BEAT_EVERY_SEC = 5.0
LIVE_AFTER_SEC = 20.0          # a PC that beat within this many seconds is "live" on the LAN
MAX_BODY = 256 * 1024
HANDLER_TIMEOUT_SEC = 10.0     # relay drops idle / slow sockets after this
MAX_SKEW_SEC = 30.0            # signed requests must be this fresh
OFFICE_NETWORKS = ("192.0.2.0/24",)
LOOPBACK = ("127.0.0.0/8", "::1/128")
H_TS, H_NONCE, H_SIG = "X-Fleet-Ts", "X-Fleet-Nonce", "X-Fleet-Sig"


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _hostname() -> str:
    return socket.gethostname()


# ------------------------------------------------------------------------------------------- signing

def sign(secret: str, method: str, path: str, ts: str, nonce: str, body: bytes) -> str:
    msg = f"{method.upper()}\n{path}\n{ts}\n{nonce}\n".encode("utf-8") + (body or b"")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _sig_ok(secret: str, method: str, path: str, ts: str, nonce: str, body: bytes, got: str) -> bool:
    if not (secret and ts and nonce and got):
        return False
    return hmac.compare_digest(sign(secret, method, path, ts, nonce, body), got)


class _NonceCache:
    def __init__(self) -> None:
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def fresh(self, nonce: str) -> bool:
        now = time.time()
        with self._lock:
            if len(self._seen) > 5000:
                self._seen = {k: v for k, v in self._seen.items() if now - v < 3 * MAX_SKEW_SEC}
            if nonce in self._seen:
                return False
            self._seen[nonce] = now
            return True


def _audit_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "FleetLink" / "audit.jsonl"


def _audit(event: dict[str, Any], path: Path | None) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as h:
            h.write(json.dumps({"ts": _now_iso(), **event}, default=str) + "\n")
    except OSError:
        _LOG.debug("fleet_link audit write failed", exc_info=True)


# --------------------------------------------------------------------------------------------- hub (server)

class LinkHub:
    """In-memory state of the relay. Thread-safe. Nothing is written to disk on the hot path except the audit log."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.beats: dict[str, dict[str, Any]] = {}          # HOST -> {"beat": {...}, "at": epoch, "ip": addr}
        self.queues: dict[str, deque] = {}                   # HOST -> pending commands
        self.replies: dict[str, dict[str, Any]] = {}         # command id -> reply
        self.open_requests: dict[str, str] = {}              # HOST -> command id of a pending open_cc

    @staticmethod
    def _key(host: str) -> str:
        return str(host or "").strip().upper()

    def record_beat(self, host: str, beat: dict[str, Any], ip: str = "") -> list[dict[str, Any]]:
        key = self._key(host)
        with self._lock:
            self.beats[key] = {"beat": beat, "at": time.time(), "ip": ip}
            q = self.queues.get(key)
            out = list(q) if q else []
            if q:
                q.clear()
            return out

    def queue_command(self, host: str, cmd: dict[str, Any]) -> None:
        key = self._key(host)
        with self._lock:
            self.queues.setdefault(key, deque(maxlen=50)).append(cmd)
            if cmd.get("action") == "open_cc":
                self.open_requests[key] = cmd["id"]

    def take_open(self, host: str) -> str | None:
        """For the watcher of a PC whose Command Center is closed: the pending open, handed out once."""
        key = self._key(host)
        with self._lock:
            cid = self.open_requests.pop(key, None)
            if cid and key in self.queues:          # the watcher opens CC; don't also deliver it on the next beat
                self.queues[key] = deque((c for c in self.queues[key] if c.get("id") != cid), maxlen=50)
            return cid

    def record_reply(self, cmd_id: str, reply: dict[str, Any]) -> None:
        with self._lock:
            self.replies[str(cmd_id)] = {**reply, "_received_at": _now_iso()}
            if len(self.replies) > 500:
                for k in list(self.replies)[:100]:
                    self.replies.pop(k, None)

    def get_reply(self, cmd_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self.replies.get(str(cmd_id))

    def status(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            return {h: {**v["beat"], "_ip": v.get("ip", ""), "_age_sec": round(now - v["at"], 1),
                        "_live": (now - v["at"]) <= LIVE_AFTER_SEC,
                        "_queued": len(self.queues.get(h) or ())}
                    for h, v in self.beats.items()}


def _make_handler(hub: LinkHub, secret: str, allowed: list, audit_path: Path | None):
    nonces = _NonceCache()
    loopback = [ipaddress.ip_network(n) for n in LOOPBACK]

    def _in(addr: str, nets: list) -> bool:
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            return False
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in n for n in nets if n.version == ip.version)

    class Handler(BaseHTTPRequestHandler):
        server_version = "FleetLink/1"
        sys_version = ""
        # A socket that sends nothing (or trickles bytes) is dropped after this many seconds, so an office-network
        # host can't tie up relay threads without ever signing a request (2026-11-25, Grok review).
        timeout = HANDLER_TIMEOUT_SEC

        def log_message(self, fmt: str, *args: Any) -> None:     # keep the console quiet
            _LOG.debug("fleet_link %s - " + fmt, self.client_address[0], *args)

        # -- helpers
        def _send(self, code: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode("utf-8")
            ts, nonce = f"{time.time():.3f}", self.headers.get(H_NONCE, "") or uuid.uuid4().hex
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            # the answer is signed over the CALLER's nonce, so it can't be swapped for another answer
            self.send_header(H_TS, ts)
            self.send_header(H_SIG, sign(secret, "RESP", self.path, ts, nonce, data))
            self.end_headers()
            self.wfile.write(data)

        def _gate(self, body: bytes) -> bool:
            """Network check + signature + freshness + replay. Sends the refusal itself."""
            addr = self.client_address[0]
            if not (_in(addr, loopback) or _in(addr, allowed)):
                _audit({"event": "refused", "why": "address not on the office network", "from": addr,
                        "path": self.path}, audit_path)
                self._send(403, {"ok": False, "error": "not allowed from this address"})
                return False
            ts, nonce, sig = (self.headers.get(H_TS, ""), self.headers.get(H_NONCE, ""),
                              self.headers.get(H_SIG, ""))
            try:
                skew = abs(time.time() - float(ts))
            except ValueError:
                skew = 1e9
            if not _sig_ok(secret, self.command, self.path, ts, nonce, body, sig):
                _audit({"event": "refused", "why": "bad signature", "from": addr, "path": self.path}, audit_path)
                self._send(403, {"ok": False, "error": "signature missing or wrong"})
                return False
            if skew > MAX_SKEW_SEC:
                self._send(403, {"ok": False, "error": "request too old or clock off by more than 30 s"})
                return False
            if not nonces.fresh(nonce):
                _audit({"event": "refused", "why": "replayed request", "from": addr, "path": self.path}, audit_path)
                self._send(403, {"ok": False, "error": "request already used"})
                return False
            return True

        def _local_only(self) -> bool:
            if not _in(self.client_address[0], loopback):
                self._send(403, {"ok": False, "error": "hub tools only from the hub PC"})
                return False
            return True

        def _read(self) -> bytes | None:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                self._send(400, {"ok": False, "error": "body too large"})
                return None
            return self.rfile.read(n) if n else b""

        @staticmethod
        def _json(raw: bytes) -> dict[str, Any] | None:
            try:
                data = json.loads(raw.decode("utf-8")) if raw else None
            except (ValueError, UnicodeDecodeError):
                return None
            return data if isinstance(data, dict) else None

        # -- routes
        def do_GET(self) -> None:  # noqa: N802
            if not self._gate(b""):
                return
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path == "/health":
                self._send(200, {"ok": True, "hub": _hostname(), "at": _now_iso()})
            elif url.path == "/status":
                if self._local_only():
                    self._send(200, {"ok": True, "pcs": hub.status()})
            elif url.path == "/reply":
                if self._local_only():
                    rid = (qs.get("id") or [""])[0]
                    rep = hub.get_reply(rid)
                    self._send(200, {"ok": True, "done": rep is not None, "reply": rep})
            elif url.path == "/open":
                host = (qs.get("host") or [""])[0]
                cid = hub.take_open(host)
                if cid:
                    _audit({"event": "open handed to watcher", "host": host, "id": cid,
                            "from": self.client_address[0]}, audit_path)
                self._send(200, {"ok": True, "open": bool(cid), "id": cid})
            else:
                self._send(404, {"ok": False, "error": "unknown path"})

        def do_POST(self) -> None:  # noqa: N802
            raw = self._read()
            if raw is None or not self._gate(raw):
                return
            body = self._json(raw)
            if body is None:
                self._send(400, {"ok": False, "error": "body must be a JSON object"})
                return
            path = urlparse(self.path).path
            if path == "/beat":
                host = str(body.get("host") or "").strip()
                if not host:
                    self._send(400, {"ok": False, "error": "host required"})
                    return
                cmds = hub.record_beat(host, body.get("beat") if isinstance(body.get("beat"), dict) else {},
                                       self.client_address[0])
                for c in cmds:
                    _audit({"event": "delivered", "host": host, "id": c.get("id"), "action": c.get("action"),
                            "to": self.client_address[0]}, audit_path)
                self._send(200, {"ok": True, "commands": cmds})
            elif path == "/reply":
                cid = str(body.get("id") or "").strip()
                if not cid:
                    self._send(400, {"ok": False, "error": "id required"})
                    return
                hub.record_reply(cid, body)
                _audit({"event": "reply", "host": body.get("host"), "id": cid, "action": body.get("action"),
                        "ok": body.get("ok"), "error": body.get("error"), "from": self.client_address[0]}, audit_path)
                self._send(200, {"ok": True})
            elif path == "/command":
                if not self._local_only():
                    return
                host = str(body.get("host") or "").strip()
                action = str(body.get("action") or "").strip()
                if not host or not action:
                    self._send(400, {"ok": False, "error": "host and action required"})
                    return
                cmd = {
                    "id": body.get("id") or f"lan_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}",
                    "action": action,
                    "params": body.get("params") if isinstance(body.get("params"), dict) else {},
                    "requested_by": _hostname(),
                    "requested_at": _now_iso(),
                }   # no secret inside: the PC trusts it because the hub's answer carrying it is signed
                hub.queue_command(host, cmd)
                _audit({"event": "queued", "host": host, "id": cmd["id"], "action": action,
                        "params": cmd["params"]}, audit_path)
                self._send(200, {"ok": True, "id": cmd["id"]})
            else:
                self._send(404, {"ok": False, "error": "unknown path"})

    return Handler


def start_hub_server(secret: str, *, bind: str = "0.0.0.0", port: int = DEFAULT_PORT, hub: LinkHub | None = None,
                     allowed_networks: tuple[str, ...] = OFFICE_NETWORKS,
                     audit_path: Path | None | str = "default") -> tuple[ThreadingHTTPServer, LinkHub, threading.Thread]:
    """Start the relay in a background thread. Returns (server, hub, thread); server.shutdown() stops it."""
    if not secret or len(secret) < 16:
        raise ValueError("fleet secret is required and must be at least 16 characters "
                         "(command_center/fleet_rpc_secret.txt)")
    hub = hub or LinkHub()
    nets = [ipaddress.ip_network(n) for n in allowed_networks]
    apath = _audit_path() if audit_path == "default" else (Path(audit_path) if audit_path else None)
    server = ThreadingHTTPServer((bind, port), _make_handler(hub, secret, nets, apath))
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, name="fleet-link-hub", daemon=True)
    t.start()
    _audit({"event": "relay started", "bind": bind, "port": port, "allowed": list(allowed_networks)}, apath)
    return server, hub, t


# ------------------------------------------------------------------------------------------ HTTP helper

class LinkError(Exception):
    pass


def _http(method: str, url: str, secret: str, body: dict[str, Any] | None = None,
          timeout: float = CLIENT_TIMEOUT_SEC) -> dict[str, Any]:
    """Signed request; the answer is only accepted when the hub's signature on it checks out."""
    data = json.dumps(body).encode("utf-8") if body is not None else b""
    path = urlparse(url).path + (f"?{urlparse(url).query}" if urlparse(url).query else "")
    ts, nonce = f"{time.time():.3f}", uuid.uuid4().hex
    headers = {H_TS: ts, H_NONCE: nonce, H_SIG: sign(secret, method, path, ts, nonce, data),
               "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data if method == "POST" else None, method=method, headers=headers)

    def _verify(resp_headers, raw: bytes) -> bool:
        rts, rsig = resp_headers.get(H_TS, ""), resp_headers.get(H_SIG, "")
        return _sig_ok(secret, "RESP", path, rts, nonce, raw, rsig)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not _verify(resp.headers, raw):
                return {"ok": False, "error": "answer not signed by the hub - ignored", "_unsigned": True}
            return json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            out = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            out = {"error": f"HTTP {exc.code}"}
        return {**out, "ok": False, "_http": exc.code}


# ---------------------------------------------------------------------------------------- PC (client)

class LinkClient:
    """Runs inside a Command Center (later) - beats to the hub, runs queued commands, posts replies.

    authorize(cmd) -> error text or None, and handle(action, params) -> result dict, are injected so the real
    Command Center passes fleet_rpc's own checks/handler (see for_command_center) and tests can pass fakes."""

    def __init__(self, hub_url: str, secret: str, host: str, *,
                 beat_fn: Callable[[], dict[str, Any]],
                 authorize: Callable[[dict[str, Any]], str | None],
                 handle: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None:
        self.hub_url = hub_url.rstrip("/")
        self.secret = secret
        self.host = host
        self.beat_fn = beat_fn
        self.authorize = authorize
        self.handle = handle
        self.handled: deque = deque(maxlen=200)       # command ids already run on this PC
        self.last_ok: float = 0.0
        self.last_error: str = ""

    def tick(self) -> bool:
        """One beat + any commands. Never raises. True when the (signed) hub answered."""
        try:
            beat = self.beat_fn() or {}
        except Exception as exc:  # noqa: BLE001
            beat = {"beat_error": str(exc)[:200]}
        try:
            resp = _http("POST", f"{self.hub_url}/beat", self.secret, {"host": self.host, "beat": beat})
        except (OSError, ValueError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            return False
        if not resp.get("ok"):
            self.last_error = str(resp.get("error") or resp)[:200]
            return False
        self.last_ok, self.last_error = time.time(), ""
        for cmd in resp.get("commands") or []:
            if isinstance(cmd, dict):
                self._run(cmd)
        return True

    def _run(self, cmd: dict[str, Any]) -> None:
        cid = str(cmd.get("id") or "")
        if not cid or cid in self.handled:
            return
        self.handled.append(cid)
        action = str(cmd.get("action") or "")
        err = None
        try:
            err = self.authorize(cmd)
        except Exception as exc:  # noqa: BLE001
            err = f"auth check failed: {exc}"
        if err:
            body: dict[str, Any] = {"ok": False, "error": err}
        else:
            try:
                body = self.handle(action, cmd.get("params") if isinstance(cmd.get("params"), dict) else {})
            except Exception as exc:  # noqa: BLE001
                body = {"ok": False, "error": str(exc)[:300]}
        reply = {"id": cid, "host": self.host, "action": action, "handled_at": _now_iso(), **body}
        try:
            _http("POST", f"{self.hub_url}/reply", self.secret, reply)
        except (OSError, ValueError):
            pass

    def run_forever(self, stop: threading.Event, every: float = BEAT_EVERY_SEC) -> None:
        while not stop.is_set():
            ok = self.tick()
            stop.wait(every if ok else 30.0)       # hub unreachable: back off, OneDrive keeps working meanwhile


def for_command_center(api: Any, hub_url: str, *, root=None) -> LinkClient:
    """The LinkClient a real Command Center would run: fleet_rpc's own auth, expiry and handler.

    The command arrived inside an answer signed with the shared secret (checked in _http), so the hub really sent
    it; fleet_rpc._auth_request then checks it exactly like a OneDrive request (hub allowlist + action + secret)."""
    try:
        import fleet_rpc as rpc
    except ImportError:
        from command_center import fleet_rpc as rpc  # type: ignore
    base = root or rpc.hub_root()
    secret = rpc._load_secret(base)

    def authorize(cmd: dict[str, Any]) -> str | None:
        err = rpc._auth_request({**cmd, "secret": secret}, base)
        if err:
            return err
        if cmd.get("action") in rpc.CONTROL_ACTIONS:
            raw = str(cmd.get("requested_at") or "")
            try:
                made = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - made).total_seconds()
            except ValueError:
                return "requested_at missing"
            if age > rpc.CONTROL_MAX_AGE_SEC:
                return f"expired: sent {int(age // 60)} min ago"
        return None

    state_path = Path(base) / "Fleet" / "Telemetry" / rpc._safe_segment(_hostname()) / "state.json"

    def beat() -> dict[str, Any]:
        status = api.job_manager.status() if getattr(api, "job_manager", None) else {}
        running = str(status.get("state") or "") in ("running", "finishing", "stopping") or bool(status.get("running"))
        out = {"cc_open": True, "run_active": running, "bot_id": status.get("bot_id"),
               "cc_version": rpc.cc_version(base), "sent_at": _now_iso()}
        # 2026-11-25: live run status + result rows ride the beat (from this PC's LOCAL telemetry file, so they
        # still reach the hub when this PC's OneDrive is broken). Whitelisted fields only - see fleet_lan_view.
        try:
            try:
                import fleet_lan_view as view
            except ImportError:
                from command_center import fleet_lan_view as view  # type: ignore
            try:
                state = json.loads(state_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                state = {}
            out.update(view.run_snapshot(state, status))
        except Exception as exc:  # noqa: BLE001 - the beat itself must always go out
            out["snapshot_error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out

    return LinkClient(hub_url, secret, _hostname(), beat_fn=beat, authorize=authorize,
                      handle=lambda action, params: rpc._handle_action(api, action, params, base))


# ------------------------------------------------------------------------------------- hub-side calls

def link_call(host: str, action: str, params: dict[str, Any] | None = None, *, secret: str,
              port: int = DEFAULT_PORT, timeout_sec: float = 30.0, poll_sec: float = 0.25) -> dict[str, Any]:
    """Queue a command for a PC through the local relay and wait for its reply (hub PC only)."""
    base = f"http://127.0.0.1:{port}"
    t0 = time.monotonic()
    # Never raises (2026-11-25, Grok review). No "id" in the answer = the command was NOT queued, so the caller
    # may safely use OneDrive instead. With an "id" it WAS queued: the caller must not send it a second time.
    try:
        sub = _http("POST", f"{base}/command", secret, {"host": host, "action": action, "params": params or {}})
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"relay unreachable: {type(exc).__name__}: {exc}"[:300], "queued": False}
    if not sub.get("ok") or not sub.get("id"):
        return {**sub, "ok": False, "queued": False, "id": None}
    cid = sub["id"]
    while time.monotonic() - t0 < timeout_sec:
        try:
            r = _http("GET", f"{base}/reply?id={cid}", secret)
        except (OSError, ValueError):
            r = {}                                  # relay hiccup: keep waiting until the timeout
        if r.get("done"):
            rep = r.get("reply") or {}
            return {"ok": bool(rep.get("ok")), "id": cid, "reply": rep,
                    "seconds": round(time.monotonic() - t0, 2)}
        time.sleep(poll_sec)
    return {"ok": False, "id": cid, "error": "timeout waiting for the PC", "seconds": round(time.monotonic() - t0, 2)}


def link_status(*, secret: str, port: int = DEFAULT_PORT) -> dict[str, Any]:
    return _http("GET", f"http://127.0.0.1:{port}/status", secret)
