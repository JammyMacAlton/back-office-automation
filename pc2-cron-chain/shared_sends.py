"""One 'sent today' record for every dialer email, shared by both PCs (2026-12-02).

Owner (12/02 11:28 AM, approved through Grok; plan item 1): "a send from Owner's PC and a send from Ops Lead's PC cannot both
go out". On 12/02 the 0 Pay list went out twice at 9:20 (a hand send on Owner's PC, then the panel button on Ops Lead's PC)
because each PC only checked its OWN state\\dialer_email_*.json receipts.

The shared record lives next to the shared Test PC2 workbook, on Owner's PC, which every PC already reaches:
    Owner's PC:  C:\\PC2 Workbook\\_control\\              (workbook_local_path's folder + \\_control)
    Ops Lead's PC:   \\\\HUB-PC\\PC2Workbook\\_control\\    (the same folder through the share)
  sent\\<kind>_<YYYYMMDD>_<run id>_<PC>.json  - a copy of every receipt (the PC's own state\\ receipt is still written)
  locks\\<kind>_<YYYYMMDD>.lock               - held only while one PC checks + sends (create-if-absent, atomic on SMB)

Every sender does: take the lock -> look again (shared + its own receipts) -> send -> write both receipts -> drop the
lock. A lock older than LOCK_STALE_S (a PC that died mid-send) is taken over.
If the shared folder cannot be reached, NOTHING is emailed (SendBlocked): an unknown is never a reason to send twice.
config.json shared_control_dir (optional) overrides the folder. Kinds = the dialer id (zero_pay, delinquent_LIST_ID_A, ...)."""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

LOCK_STALE_S = 15 * 60
SENT_DIR = "sent"
LOCK_DIR = "locks"


class SendBlocked(RuntimeError):
    """The shared record could not be checked, or another PC is sending this list right now. Nothing was emailed."""


class AlreadySent(RuntimeError):
    """Today's list was already emailed (by this PC or the other one). Nothing was emailed again."""

    def __init__(self, msg: str, receipt: dict | None = None):
        super().__init__(msg)
        self.receipt = receipt or {}


def control_dir(cfg: dict | None) -> Path | None:
    cfg = cfg or {}
    over = str(cfg.get("shared_control_dir") or "").strip()
    if over:
        return Path(over)
    wb = str(cfg.get("workbook_local_path") or "").strip()
    return Path(wb).parent / "_control" if wb else None


def under_test() -> bool:
    return "unittest" in sys.modules and any(m.startswith("test_") for m in list(sys.modules))


def resolve(cfg: dict | None, state_dir_in_use, real_state_dir) -> Path | None:
    """The REAL shared folder only for a real run: the sender is using this PC's real state\\ folder and no test suite is
    loaded. Tests / sandboxes get a fresh empty throwaway folder per send, so a fake send can never land in the real record
    (and existing tests behave exactly as before). Tests of THIS feature patch resolve() to a shared temp folder."""
    try:
        same = Path(state_dir_in_use).resolve() == Path(real_state_dir).resolve()
    except OSError:
        same = False
    if under_test() or not same:
        return Path(tempfile.mkdtemp(prefix="pc2_shared_test_"))
    return control_dir(cfg)


def counts_as_sent(data: dict) -> bool:
    """Same rule as auto_LIST_ID_A._receipt_counts_as_sent: the server accepted someone, and it was not a test_only send."""
    if not isinstance(data, dict) or data.get("test_only"):
        return False
    if data.get("accepted"):
        return True
    return bool(data.get("message_id") and data.get("to"))


def _need(cdir: Path | None) -> Path:
    if cdir is None:
        raise SendBlocked("this PC's config.json has no workbook_local_path, so the shared sent-today record cannot be found"
                          " - nothing was emailed")
    return Path(cdir)


def shared_receipts(cdir: Path | None, kind: str, day: datetime) -> list[dict]:
    """Today's shared receipts for this kind. An unreadable one comes back as {unreadable: True} (treated as sent).
    Raises SendBlocked when the folder cannot be reached."""
    d = _need(cdir) / SENT_DIR
    try:
        d.mkdir(parents=True, exist_ok=True)
        paths = sorted(d.glob(f"{kind}_{day:%Y%m%d}_*.json"))
    except OSError as exc:
        raise SendBlocked(f"cannot reach the shared sent-today record {d} ({exc}) - nothing was emailed") from exc
    out = []
    for p in paths:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
            data = dict(data, _path=str(p))
            out.append(data)
        except (OSError, ValueError) as exc:
            out.append({"unreadable": True, "_path": str(p), "error": f"{type(exc).__name__}: {exc}"})
    return out


def sent_receipt(receipts: list[dict]) -> dict | None:
    """The receipt that says it already went out (an unreadable one counts, to be safe), or None."""
    for r in receipts:
        if r.get("unreadable") or counts_as_sent(r):
            return r
    return None


def describe(r: dict) -> str:
    if r.get("unreadable"):
        return f"a receipt that could not be read ({r.get('_path')}) - treated as sent"
    when = str(r.get("sent_at") or "")
    when = when[11:16] if len(when) >= 16 else when or "?"
    rows = r.get("rows")
    return (f"at {when} by {r.get('sent_by_pc') or '?'}" + (f" ({int(rows):,} rows)" if rows is not None else "")
            + f" to {', '.join(r.get('accepted') or r.get('to') or []) or '?'}")


def check_not_sent(cdir: Path | None, kind: str, day: datetime, local: list[dict] | None = None) -> None:
    """Raise AlreadySent when today's list for this kind already went out (shared record or this PC's own receipts)."""
    r = sent_receipt(shared_receipts(cdir, kind, day)) or sent_receipt(list(local or []))
    if r:
        raise AlreadySent(f"today's {label(kind)} was already emailed {describe(r)} - not sent again", r)


LABELS = {"zero_pay": "0 Pay list", "delinquent_LIST_ID_A": "LIST_ID_A list",}


def label(kind: str) -> str:
    return LABELS.get(kind, f"{kind} list")


def record(cdir: Path | None, kind: str, rec: dict, run_id: str) -> Path | None:
    """Copy a receipt into the shared record. Never raises (the email already went; the PC's own receipt exists)."""
    try:
        d = _need(cdir) / SENT_DIR
        d.mkdir(parents=True, exist_ok=True)
        day = str(rec.get("sent_at") or datetime.now().isoformat())[:10].replace("-", "")
        host = str(rec.get("sent_by_pc") or socket.gethostname())
        safe_run = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(run_id))
        p = d / f"{kind}_{day}_{safe_run}_{host}.json"
        tmp = p.with_name(f".{p.name}.tmp{os.getpid()}")
        body = {k: v for k, v in rec.items() if not str(k).startswith("_")}
        tmp.write_text(json.dumps(dict(body, shared_kind=kind), indent=1, default=str), encoding="utf-8")
        os.replace(tmp, p)
        return p
    except Exception:  # noqa: BLE001
        return None


class send_lock:
    """with send_lock(cdir, kind, day, run_id): ...  - only one PC checks + sends this list at a time."""

    def __init__(self, cdir: Path | None, kind: str, day: datetime, run_id: str = ""):
        self.path = _need(cdir) / LOCK_DIR / f"{kind}_{day:%Y%m%d}.lock"
        self.kind, self.run_id = kind, run_id
        self.held = False

    def _create(self) -> None:
        fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"pc": socket.gethostname(), "pid": os.getpid(), "run_id": self.run_id,
                                 "at": datetime.now().isoformat(timespec="seconds")}))
        self.held = True

    def __enter__(self) -> "send_lock":
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SendBlocked(f"cannot reach the shared send lock folder {self.path.parent} ({exc}) - nothing was emailed") from exc
        for attempt in (1, 2):
            try:
                self._create()
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    holder = self.path.read_text(encoding="utf-8")[:200]
                except OSError:
                    age, holder = 0.0, "?"
                if attempt == 1 and age > LOCK_STALE_S:
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                raise SendBlocked(f"another sender is emailing the {label(self.kind)} right now ({holder}) - nothing was "
                                  "emailed from here") from None
            except OSError as exc:
                raise SendBlocked(f"cannot take the shared send lock {self.path} ({exc}) - nothing was emailed") from exc
        raise SendBlocked(f"could not take the shared send lock {self.path} - nothing was emailed")

    def __exit__(self, *exc) -> None:
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
