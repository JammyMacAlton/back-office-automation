"""Patch Notes — curated release log + auto publish diffs for Command Center UI."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from paths import hub_root

PATCH_NOTES_NAME = "patch_notes.json"


def patch_notes_path(root: Path | None = None) -> Path:
    base = root or hub_root()
    return base / "command_center" / PATCH_NOTES_NAME


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _today() -> str:
    return date.today().isoformat()


def load_patch_notes(root: Path | None = None) -> dict[str, Any]:
    path = patch_notes_path(root)
    if not path.is_file():
        return {"releases": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"releases": []}
    if not isinstance(data, dict):
        return {"releases": []}
    releases = data.get("releases")
    if not isinstance(releases, list):
        data["releases"] = []
    return data


def save_patch_notes(data: dict[str, Any], root: Path | None = None) -> None:
    path = patch_notes_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _normalize_item(raw: dict) -> dict[str, str]:
    target = str(raw.get("target") or "bot").strip().lower()
    if target not in ("bot", "command_center"):
        target = "bot"
    return {
        "target": target,
        "bot_id": str(raw.get("bot_id") or "").strip(),
        "bot_name": str(raw.get("bot_name") or "").strip(),
        "version": str(raw.get("version") or "").strip(),
        "summary": str(raw.get("summary") or "").strip(),
    }


def _release_sort_key(release: dict) -> tuple[str, str]:
    day = str(release.get("date") or "")
    published = str(release.get("published_at") or "")
    rid = str(release.get("id") or "")
    return (day, published, rid)


def _item_key(day: str, bot_id: str, version: str) -> tuple[str, str, str]:
    return (day, bot_id.strip().lower(), version.strip())


def _existing_item_keys(releases: list[dict]) -> set[tuple[str, str, str]]:
    keys: set[tuple[str, str, str]] = set()
    for release in releases:
        day = str(release.get("date") or "")
        for item in release.get("items") or []:
            if not isinstance(item, dict):
                continue
            bid = str(item.get("bot_id") or "").strip().lower()
            ver = str(item.get("version") or "").strip()
            if bid and ver:
                keys.add(_item_key(day, bid, ver))
    return keys


def append_manual_release(
    items: list[dict],
    *,
    cc_version: str = "",
    release_id: str = "",
    day: str = "",
    root: Path | None = None,
) -> dict:
    """Append a manual release block. Returns the release dict."""
    data = load_patch_notes(root)
    releases: list[dict] = list(data.get("releases") or [])
    today = day or _today()
    rid = release_id or f"{today}-manual-{len(releases) + 1}"
    release = {
        "id": rid,
        "date": today,
        "published_at": _now_iso(),
        "source": "manual",
        "cc_version": str(cc_version or "").strip(),
        "items": [_normalize_item(item) for item in items if isinstance(item, dict)],
    }
    releases.append(release)
    data["releases"] = releases
    save_patch_notes(data, root)
    return release


def _bot_version_map(stamp: dict | None) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    if not isinstance(stamp, dict):
        return out
    raw = stamp.get("bot_versions") or {}
    if not isinstance(raw, dict):
        return out
    for bot_id, meta in raw.items():
        if isinstance(meta, dict):
            out[str(bot_id)] = {
                "name": str(meta.get("name") or bot_id),
                "version": str(meta.get("version") or ""),
            }
        else:
            out[str(bot_id)] = {"name": str(bot_id), "version": str(meta or "")}
    return out


def _publish_summary(old_ver: str, new_ver: str) -> str:
    old = str(old_ver or "").strip()
    new = str(new_ver or "").strip()
    if old and new and old != new:
        return f"Published v{old} → v{new}"
    if new:
        return f"Published v{new}"
    return "Published (version unknown)"


def record_publish_diff(
    old_stamp: dict | None,
    new_stamp: dict,
    target: str,
    *,
    root: Path | None = None,
) -> dict | None:
    """Append a publish-sourced release when CC or bot versions changed."""
    if not isinstance(new_stamp, dict):
        return None

    old_bots = _bot_version_map(old_stamp)
    new_bots = _bot_version_map(new_stamp)
    old_cc = str((old_stamp or {}).get("cc_version") or "").strip()
    new_cc = str(new_stamp.get("cc_version") or "").strip()

    items: list[dict] = []
    all_ids = sorted(set(old_bots.keys()) | set(new_bots.keys()))
    for bot_id in all_ids:
        old_meta = old_bots.get(bot_id, {})
        new_meta = new_bots.get(bot_id, {})
        old_ver = str(old_meta.get("version") or "")
        new_ver = str(new_meta.get("version") or "")
        if not new_ver or old_ver == new_ver:
            continue
        items.append(
            {
                "target": "bot",
                "bot_id": bot_id,
                "bot_name": str(new_meta.get("name") or old_meta.get("name") or bot_id),
                "version": new_ver,
                "summary": _publish_summary(old_ver, new_ver),
            }
        )

    cc_changed = bool(new_cc and new_cc != old_cc)
    if cc_changed:
        items.insert(
            0,
            {
                "target": "command_center",
                "bot_id": "",
                "bot_name": "Command Center",
                "version": new_cc,
                "summary": _publish_summary(old_cc, new_cc),
            },
        )

    if not items:
        return None

    data = load_patch_notes(root)
    releases: list[dict] = list(data.get("releases") or [])
    today = _today()
    existing = _existing_item_keys(releases)

    filtered: list[dict] = []
    for raw in items:
        item = _normalize_item(raw)
        bid = item.get("bot_id") or ""
        ver = item.get("version") or ""
        if item.get("target") == "bot" and bid and ver:
            if _item_key(today, bid, ver) in existing:
                continue
        filtered.append(item)

    if not filtered:
        return None

    publish_id = str(new_stamp.get("publish_id") or "")
    safe_target = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(target or "publish")).strip("-") or "publish"
    rid = f"{today}-publish-{safe_target}"
    if publish_id:
        rid = f"{today}-publish-{publish_id[:24]}"

    release = {
        "id": rid,
        "date": today,
        "published_at": str(new_stamp.get("published_at") or _now_iso()),
        "source": "publish",
        "cc_version": new_cc,
        "publish_target": str(target or ""),
        "publish_id": publish_id,
        "items": filtered,
    }
    releases.append(release)
    data["releases"] = releases
    save_patch_notes(data, root)
    return release


def list_releases(
    limit: int = 100,
    bot_id: str = "",
    query: str = "",
    root: Path | None = None,
) -> list[dict]:
    """Return releases newest-first, optionally filtered."""
    data = load_patch_notes(root)
    releases = list(data.get("releases") or [])
    releases.sort(key=_release_sort_key, reverse=True)

    bot_filter = str(bot_id or "").strip().lower()
    q = str(query or "").strip().lower()

    out: list[dict] = []
    for release in releases:
        if not isinstance(release, dict):
            continue
        items = [i for i in (release.get("items") or []) if isinstance(i, dict)]
        if bot_filter:
            if bot_filter in ("command_center", "command-center", "cc"):
                items = [i for i in items if str(i.get("target") or "") == "command_center"]
            else:
                items = [
                    i
                    for i in items
                    if str(i.get("bot_id") or "").strip().lower() == bot_filter
                ]
        if q:
            items = [
                i
                for i in items
                if q in str(i.get("summary") or "").lower()
                or q in str(i.get("bot_name") or "").lower()
                or q in str(i.get("version") or "").lower()
            ]
        if bot_filter or q:
            if not items:
                continue
            release = {**release, "items": items}
        out.append(release)
        if len(out) >= max(1, int(limit or 100)):
            break
    return out
