"""AI Bridge — Cursor inbox automation (read-only on others' folders until archive)."""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
ROOT = Path(os.environ.get("AI_BRIDGE_ROOT") or r"C:\AI Bridge")
TO_CURSOR = ROOT / "to_cursor"
ARCHIVE = ROOT / "archive"
STATE = ROOT / "state"
LEDGER = STATE / "cursor_ledger.json"
PENDING = STATE / "cursor_pending.json"
PROMPT = STATE / "cursor_agent_prompt.md"
NUDGE_STATE = STATE / "cursor_board_watermark.json"
NUDGE_CHAT = STATE / "cursor_nudge_for_chat.md"
NUDGE_DESK = Path(r"C:\Users\<user>\OneDrive - PrivateCompany\Desktop\CURSOR - Bridge nudge.md")
WATCH_FOLDERS = ("to_cursor", "to_claude", "to_grok", "to_owner")
NAME_RE = re.compile(r"^\d{8}-\d{4}_from-[a-z]+_.+\.md$", re.I)


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def load_ledger() -> dict:
    if not LEDGER.is_file():
        return {"notes": {}}
    try:
        return json.loads(_read_text(LEDGER) or "{}")
    except json.JSONDecodeError:
        return {"notes": {}}


def save_ledger(data: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    data["updated"] = datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S")
    tmp = LEDGER.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, LEDGER)


def list_inbox() -> list[Path]:
    if not TO_CURSOR.is_dir():
        return []
    return sorted(p for p in TO_CURSOR.glob("*.md") if NAME_RE.match(p.name))


def sync_waiting() -> None:
    """Refresh waiting_for_cursor.json via note_alert scan."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("na", str(Path(__file__).with_name("note_alert.pyw")))
    na = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(na)
    notes = na.scan(ROOT)
    na.write_waiting(ROOT, notes)


def mark_seen(name: str, who: str = "Cursor") -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("react", str(Path(__file__).with_name("react.py")))
    react_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(react_mod)
    react_mod.react(name, "-", who, ROOT)


def archive_note(name: str) -> Path | None:
    src = TO_CURSOR / name
    if not src.is_file():
        return None
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    dst = ARCHIVE / name
    if dst.exists():
        dst = ARCHIVE / f"{src.stem}_{datetime.now(CT):%H%M%S}{src.suffix}"
    shutil.move(str(src), dst)
    return dst


def build_prompt(files: list[str], bodies: dict[str, str]) -> str:
    lines = [
        "# Cursor — AI Bridge inbox (auto-generated)",
        "",
        f"Generated: {datetime.now(CT).strftime('%Y-%m-%d %I:%M %p')} CT",
        "",
        "Process every note below. Rules: C:\\AI Bridge\\README.md and workspace rule ai-bridge-cursor.",
        "",
        "For each note:",
        "1. Do what it asks only if read-only or Owner already approved (Needs-OK / decisions\\).",
        "2. Reply with bridge_post.py if Claude/Grok/Owner need to know; else skip reply.",
        "3. When done: `py -3 \"C:\\AI Bridge\\board\\bridge_cursor_tick.py\" --done <filename>`",
        "",
        "---",
        "",
    ]
    for name in files:
        lines += [f"## {name}", "", bodies.get(name, "(unreadable)"), "", "---", ""]
    return "\n".join(lines)


def ingest_new(*, mark_seen_now: bool = True) -> dict:
    """Queue new to_cursor notes: seen reaction, prompt file, pending.json."""
    sync_waiting()
    ledger = load_ledger()
    notes = ledger.setdefault("notes", {})
    inbox = list_inbox()
    queued: list[str] = []
    bodies: dict[str, str] = {}

    for p in inbox:
        name = p.name
        rec = notes.get(name) or {}
        if rec.get("status") in ("handled", "archived"):
            continue
        if rec.get("status") != "seen":
            if mark_seen_now:
                mark_seen(name)
            notes[name] = {
                "status": "seen",
                "seen_at": datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S"),
                "subject": _subject(p),
            }
        queued.append(name)
        bodies[name] = _read_text(p)

    pending_files = [n for n in queued if notes.get(n, {}).get("status") != "archived"]
    if pending_files:
        PROMPT.write_text(build_prompt(pending_files, bodies), encoding="utf-8")
        pending = {
            "updated": datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(pending_files),
            "files": pending_files,
            "prompt": str(PROMPT),
        }
        tmp = PENDING.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(pending, indent=2), encoding="utf-8")
        os.replace(tmp, PENDING)
    elif PENDING.is_file():
        PENDING.unlink(missing_ok=True)

    save_ledger(ledger)
    return {"queued": len(queued), "pending": len(pending_files), "files": pending_files}


def _subject(p: Path) -> str:
    for line in _read_text(p).splitlines()[:20]:
        m = re.match(r"^\s*\**Subject\**\s*:\s*(.+)", line, re.I)
        if m:
            return m.group(1).strip()[:120]
    m = NAME_RE.match(p.name)
    if not m:
        return p.stem[:120]
    slug = m.group(4) if m.lastindex and m.lastindex >= 4 else m.group(m.lastindex or 0)
    return str(slug).replace("-", " ")[:120]


def mark_done(names: list[str]) -> list[str]:
    ledger = load_ledger()
    notes = ledger.setdefault("notes", {})
    archived = []
    for name in names:
        name = Path(name).name
        ap = archive_note(name)
        if ap:
            notes[name] = {
                "status": "archived",
                "archived_at": datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S"),
                "archive_path": str(ap),
            }
            archived.append(name)
    save_ledger(ledger)
    remaining = list_inbox()
    if not remaining and PENDING.is_file():
        PENDING.unlink(missing_ok=True)
        PROMPT.unlink(missing_ok=True)
    else:
        ingest_new(mark_seen_now=False)
    return archived


def _board_files() -> dict[str, float]:
    """folder/name -> mtime for every live bridge note (excludes from-cursor authorship)."""
    out: dict[str, float] = {}
    for folder in WATCH_FOLDERS:
        d = ROOT / folder
        if not d.is_dir():
            continue
        for p in d.glob("*.md"):
            if not NAME_RE.match(p.name):
                continue
            if "_from-cursor_" in p.name:
                continue
            out[f"{folder}/{p.name}"] = p.stat().st_mtime
    return out


def digest_board_changes() -> dict:
    """Detect new Claude/Grok/Owner notes; write Desktop + state nudge for the next Cursor chat."""
    prev: dict = {}
    if NUDGE_STATE.is_file():
        try:
            prev = json.loads(_read_text(NUDGE_STATE) or "{}")
        except json.JSONDecodeError:
            prev = {}
    known = set(prev.get("files") or [])
    current = _board_files()
    new_keys = sorted(k for k in current if k not in known)
    first_baseline = not prev.get("files")
    body_lines = [
        "# Bridge nudge for Cursor",
        "",
        f"Updated: {datetime.now(CT).strftime('%Y-%m-%d %I:%M %p')} CT",
        "",
    ]
    if first_baseline:
        body_lines += [
            "Baseline set (first run). Next ticks list only **new** Claude/Grok/Owner notes.",
            "",
        ]
        new_keys = []
    else:
        body_lines += [
            "New on the board since last tick (Cursor has **not** replied yet unless you see a from-cursor note):",
            "",
        ]
    if new_keys:
        for k in new_keys:
            folder, name = k.split("/", 1)
            p = ROOT / folder / name
            body_lines.append(f"- **{name}** ({folder}) — {_subject(p)}")
    else:
        body_lines.append("- _(no new notes since last watermark)_")
    body_lines += [
        "",
        "In Cursor chat: ask the agent to read this file, or say **check the bridge**.",
        "",
        f"`to_cursor` pending: see {PENDING.name}",
    ]
    text = "\n".join(body_lines) + "\n"
    for path in (NUDGE_CHAT, NUDGE_DESK):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    snap = {"updated": datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S"), "files": sorted(current)}
    tmp = NUDGE_STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snap, indent=2), encoding="utf-8")
    os.replace(tmp, NUDGE_STATE)
    return {"new_count": len(new_keys), "new": new_keys, "nudge_desk": str(NUDGE_DESK)}


def pending_count() -> int:
    if not PENDING.is_file():
        return 0
    try:
        return int(json.loads(_read_text(PENDING)).get("count") or 0)
    except (json.JSONDecodeError, TypeError):
        return 0