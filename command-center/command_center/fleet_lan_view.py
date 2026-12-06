"""Computers tab over the office-network link (2026-11-25, Owner: items 1 + 2).

1. A PC's live run status and result rows reach the hub on its 5 s link check-in. They come from that PC's own
   local telemetry file, so they keep flowing even when its OneDrive is broken. OneDrive stays the backup.
2. A PC that is live on the link but whose OneDrive heartbeat is more than ONEDRIVE_STALE_SEC old is flagged.
   Its OneDrive is broken: its results and updates are not syncing. Ops Lead's PC sat like that from 11/24 08:17.

The link is signed but NOT encrypted (plain HTTP on the office network). So result rows travel with a short
whitelist of fields only: no customer name, and long digit runs (card / account numbers) are masked.

PC side: run_snapshot() builds the extra beat fields.
Hub side: overlay_computers() / overlay_telemetry() lay them over the OneDrive rows. Every function here returns
its input unchanged on any problem, so the Computers tab can never get worse than the OneDrive-only view.
Python 3.12 compatible: the exe runs 3.12.
"""

import re
import time
from datetime import datetime, timezone

ONEDRIVE_STALE_SEC = 2 * 3600
MAX_ROWS = 8
MAX_COUNTERS = 30
SAFE_ROW_FIELDS = ("ts", "quote_id", "status", "error_type", "loan_id", "error_message")
RUNNING_STATES = ("running", "finishing", "stopping")

# 2026-11-25 Grok review rounds 1-3: the same masking core as the PC2 Link (pc2_link\link_snapshot.py).
# ===== MASK CORE - keep byte-identical in pc2_link\link_snapshot.py and command_center\fleet_lan_view.py =====
# edges: no digit, letter or dot next to a number - so digits inside a SHA-256 hash or a version are never masked;
# separators only inside card-style groups of 4 - so a log time like "2026-11-24 15:00" is never one long number;
# phone separators are '-', '.' or ONE space (never a line break, so two CSV rows can't form a phone number)
_PHONE = re.compile(r"\(\d{3}\) ?\d{3}[-. ]\d{4}\b|\b\d{3}[-. ]\d{3}[-. ]\d{4}\b")
_CVV = re.compile(r"(?i)\b(cvv2?|cvc2?|cid|security code)(\W{0,3})\d{3,4}\b")
_CARD = re.compile(r"(?<![\w.])\d{4}(?:[ -]\d{4}){2,3}(?:[ -]\d{1,4})?(?![\w.])")
_LONG = re.compile(r"(?<![\w.])\d{8,}(?![\w.])")
_SCI = re.compile(r"\b\d(?:\.\d+)?E\+\d+\b", re.IGNORECASE)
_DATEISH = re.compile(r"20\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(\d{6})?")


def _last4(m):
    digits = re.sub(r"\D", "", m.group(0))
    return m.group(0) if _DATEISH.fullmatch(digits) else "####" + digits[-4:]


def mask_text(s):
    s = _CVV.sub(lambda m: m.group(1) + m.group(2) + "***", s)
    s = _PHONE.sub(lambda m: "###-###-" + re.sub(r"\D", "", m.group(0))[-4:], s)
    s = _CARD.sub(_last4, s)
    s = _LONG.sub(_last4, s)
    return _SCI.sub("####", s)
# ===== END MASK CORE =====


def mask(text, limit=200):
    """Short, single-line text with card / account / phone numbers and a labelled CVV masked (mask_text)."""
    return mask_text(" ".join(str(text or "").split()))[:limit]


def safe_row(row):
    if not isinstance(row, dict):
        return {}
    return {k: mask(row.get(k), 160) for k in SAFE_ROW_FIELDS if row.get(k) not in (None, "")}


def _num(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v))
    except (TypeError, ValueError):
        return None


def run_snapshot(state, job_status=None):
    """PC side: the extra beat fields, from this PC's own telemetry state.json and its live JobManager status."""
    state = state if isinstance(state, dict) else {}
    job = job_status if isinstance(job_status, dict) else {}
    counters = {}
    for k, v in list((state.get("counters") or job.get("counters") or {}).items())[:MAX_COUNTERS]:
        n = _num(v)
        if n is not None:
            counters[mask(k, 40)] = n
    rows = [safe_row(r) for r in list(state.get("recent_rows") or [])[-MAX_ROWS:]]
    last = safe_row(state.get("last_row")) if state.get("last_row") else {}
    run_state = str(job.get("state") or ("running" if state.get("run_active") else "idle"))
    return {
        "user": mask(state.get("user"), 60),
        "run_state": run_state,
        "run_id": mask(state.get("run_id"), 40),
        "bot_name": mask(state.get("bot_name") or state.get("bot_id"), 80),
        "bot_version": mask(state.get("bot_version"), 20),
        "run_started_at": mask(state.get("run_started_at"), 40),
        "run_message": mask(state.get("run_message"), 200),
        "counters": counters,
        "rows": [r for r in rows if r],
        "last_row": last,
        "state_updated_at": mask(state.get("updated_at"), 40),
    }


# ---------------------------------------------------------------------------------------------------- hub side

def _lan_snapshot():
    try:
        try:
            from fleet_rpc import lan_snapshot
        except ImportError:
            from command_center.fleet_rpc import lan_snapshot  # type: ignore
        return lan_snapshot() or {}
    except Exception:  # noqa: BLE001
        return {}


def _age_sec(iso, now=None):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (now or time.time()) - dt.timestamp())
    except (TypeError, ValueError):
        return None


def _live(snap):
    return {str(h).upper(): b for h, b in (snap or {}).items() if isinstance(b, dict) and b.get("_live")}


def _apply_beat(item, b, now):
    od_age = _age_sec(item.get("seen_at"), now)
    item["lan_live"] = True
    item["lan_ip"] = b.get("_ip") or ""
    item["onedrive_age_sec"] = None if od_age is None else int(od_age)
    item["onedrive_stale"] = od_age is None or od_age > ONEDRIVE_STALE_SEC
    item["online"] = True
    item["stale"] = False
    item["not_reporting"] = False
    item["telemetry_stale"] = False
    item["seen_at"] = b.get("sent_at") or item.get("seen_at")
    if b.get("run_active"):
        rs = str(b.get("run_state") or "running")
        item["run_state"] = rs if rs in RUNNING_STATES else "running"
        item["counters"] = dict(b.get("counters") or {})
        item["activity"] = "Running " + (b.get("bot_name") or b.get("bot_id") or "a bot")
        item["presence"] = "running_fresh"
    elif item.get("run_state") in RUNNING_STATES:
        item["run_state"] = "idle"
        item["counters"] = {}
        item["activity"] = "Idle"
        item["presence"] = "idle"
    return item


def overlay_computers(rows, snap=None, now=None):
    """Hub: lay the live link view over the Computers rows. Returns `rows` unchanged on any problem."""
    try:
        live = _live(_lan_snapshot() if snap is None else snap)
        if not live:
            return rows
        now = now or time.time()
        out, seen = [], set()
        for row in rows or []:
            item = dict(row)
            host = str(item.get("hostname") or "").upper()
            if host in live:
                seen.add(host)
                item = _apply_beat(item, live[host], now)
            out.append(item)
        for host, b in sorted(live.items()):
            if host not in seen:     # live on the link but no OneDrive heartbeat at all
                out.append(_apply_beat({"hostname": host, "user": b.get("user") or "", "run_state": "idle",
                                        "cc_version": b.get("cc_version") or ""}, b, now))
        return out
    except Exception:  # noqa: BLE001
        return rows


def overlay_telemetry(payload, host, snap=None):
    """Hub: the detail panel for one PC. Live link data wins when it is newer. Returns `payload` on any problem."""
    try:
        b = _live(_lan_snapshot() if snap is None else snap).get(str(host or "").upper())
        if not b:
            return payload
        base = dict(payload) if isinstance(payload, dict) and payload.get("ok") else {
            "ok": True, "hostname": host, "state": {}, "rows": [], "counters": {}, "workers": {}, "run_active": False}
        state = dict(base.get("state") or {})
        same_run = b.get("run_id") and b.get("run_id") == state.get("run_id")
        newer = (_age_sec(b.get("state_updated_at")) or 1e12) < (_age_sec(state.get("updated_at")) or 1e12)
        if not (same_run or newer or not state):
            base["via"] = "onedrive"
            return base
        for k in ("run_id", "bot_name", "bot_version", "run_started_at", "run_message", "user"):
            if b.get(k):
                state[k] = b[k]
        state["run_active"] = bool(b.get("run_active"))
        state["updated_at"] = b.get("state_updated_at") or b.get("sent_at") or state.get("updated_at")
        base["state"] = state
        base["run_active"] = bool(b.get("run_active"))
        if b.get("counters"):
            base["counters"] = dict(b["counters"])
        if b.get("rows") and (not same_run or len(b["rows"]) >= len(base.get("rows") or [])):
            base["rows"] = list(b["rows"])
        base["via"] = "lan"
        return base
    except Exception:  # noqa: BLE001
        return payload
