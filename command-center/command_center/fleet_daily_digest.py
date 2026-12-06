"""Rolling-window digest: readable bot/hub release notes (on-demand, patch notes only)."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Any

try:
    from email_report import (
        _EMAIL_CARD_BORDER,
        _EMAIL_HEADER_BG,
        _EMAIL_HEADER_INK,
        _EMAIL_HEADER_MUTED,
        _CC_FONT,
    )
    from fleet_health_report import _SHARED_PUBLISH_DEST, fleet_data_roots
    from fleet_plain_desc import plain_description_for
    from paths import hub_root
    from publish_sync import (
        FLEET_DIRNAME,
        OFFLINE_AFTER_SEC,
        SHARED_DEST,
        cc_version,
        dest_exe_dir,
        is_fleet_conflict_hostname,
        read_json,
    )
except ImportError:
    from command_center.email_report import (  # type: ignore[no-redef]
        _EMAIL_CARD_BORDER,
        _EMAIL_HEADER_BG,
        _EMAIL_HEADER_INK,
        _EMAIL_HEADER_MUTED,
        _CC_FONT,
    )
    from command_center.fleet_health_report import (  # type: ignore[no-redef]
        _SHARED_PUBLISH_DEST,
        fleet_data_roots,
    )
    from command_center.fleet_plain_desc import plain_description_for  # type: ignore[no-redef]
    from command_center.paths import hub_root  # type: ignore[no-redef]
    from command_center.publish_sync import (  # type: ignore[no-redef]
        FLEET_DIRNAME,
        OFFLINE_AFTER_SEC,
        SHARED_DEST,
        cc_version,
        dest_exe_dir,
        is_fleet_conflict_hostname,
        read_json,
    )
NC_BOT_ID = "new-conversion-bot"
LOAN_ID_ERROR_TOKEN = "LOAN_ID_ERROR"
TELEMETRY_SUB = Path("Fleet") / "Telemetry"


@dataclass
class RunManifest:
    hostname: str
    run_id: str
    bot_id: str
    bot_name: str
    bot_version: str
    started_at: datetime | None
    finished_at: datetime | None
    state: str
    counters: dict[str, Any]
    output_path: str
    csv_basename: str
    duration_sec: float | None
    source_root: str
    outcomes: dict[str, int] = field(default_factory=dict)
    fixes_rows: int | None = None


@dataclass
class BlogGroup:
    """One product (hub or bot) with ordered change blurbs for the digest."""

    key: str
    display_name: str
    latest_version: str
    changes: list[str]
    is_hub: bool = False


@dataclass
class DigestMeta:
    generated_at: datetime
    window_start: datetime
    window_end: datetime
    hours: float
    activity_hours: float
    activity_start: datetime
    run_count: int
    rows_attempted: int
    telemetry_roots: list[str]
    hosts_seen: list[str]
    hosts_stale: list[str]
    blind_spots: list[str]


KNOWN_FLEET_HOSTS: dict[str, str] = {
    "HUB-PC": "Owner",
    "OPS-PC": "Ops Lead",
    "PRIV-PC3": "Operator C",
    "PC-02": "Operator B",
    "PRIV-PC4": "Operator D",
}


def _parse_iso_dt(text: str) -> datetime | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt.astimezone()
    except ValueError:
        return None


def telemetry_search_roots(hub: Path | None = None) -> list[Path]:
    """Fleet/Telemetry folders under hub dist, shared publish, and project Fleet/."""
    roots: list[Path] = []
    seen: set[str] = set()
    base = hub or hub_root()

    def add(candidate: Path) -> None:
        tele = candidate / TELEMETRY_SUB
        if not tele.is_dir():
            return
        try:
            key = str(tele.resolve()).casefold()
        except OSError:
            return
        if key in seen:
            return
        seen.add(key)
        roots.append(tele)

    dist = base / "dist" / "Command Center"
    add(dist)
    add(base)
    if SHARED_DEST.is_dir():
        add(dest_exe_dir(SHARED_DEST))
        add(SHARED_DEST)
    for hub_candidate in fleet_data_roots():
        add(hub_candidate / "dist" / "Command Center")
        add(hub_candidate)
    return roots


def fleet_heartbeat_dirs(hub: Path | None = None) -> list[Path]:
    base = hub or hub_root()
    dirs: list[Path] = []
    seen: set[str] = set()
    for candidate in (
        base / "dist" / "Command Center" / FLEET_DIRNAME,
        dest_exe_dir(_SHARED_PUBLISH_DEST) / FLEET_DIRNAME,
        _SHARED_PUBLISH_DEST / FLEET_DIRNAME,
    ):
        if not candidate.is_dir():
            continue
        key = str(candidate).casefold()
        if key in seen:
            continue
        seen.add(key)
        dirs.append(candidate)
    return dirs


def discover_telemetry_manifests(
    since: datetime,
    until: datetime,
    *,
    hub: Path | None = None,
) -> list[RunManifest]:
    """Collect run manifests in [since, until], dedupe by (hostname, run_id)."""
    by_key: dict[tuple[str, str], RunManifest] = {}

    for tele_root in telemetry_search_roots(hub):
        for manifest_path in tele_root.glob("*/runs/*/manifest.json"):
            if not manifest_path.is_file():
                continue
            host_dir = manifest_path.parent.parent.parent.name
            if is_fleet_conflict_hostname(host_dir):
                continue
            try:
                data = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            hostname = str(data.get("hostname") or host_dir).strip()
            run_id = str(data.get("run_id") or manifest_path.parent.name).strip()
            if not hostname or not run_id:
                continue

            started = _parse_iso_dt(str(data.get("started_at") or ""))
            finished = _parse_iso_dt(str(data.get("finished_at") or ""))
            anchor = finished or started
            if anchor is None:
                continue
            if anchor < since or anchor > until:
                continue

            duration: float | None = None
            if started and finished:
                duration = max(0.0, (finished - started).total_seconds())

            csv_path = str(data.get("csv_path") or "")
            csv_base = Path(csv_path).name if csv_path else ""

            run = RunManifest(
                hostname=hostname,
                run_id=run_id,
                bot_id=str(data.get("bot_id") or ""),
                bot_name=str(data.get("bot_name") or data.get("bot_id") or ""),
                bot_version=str(data.get("bot_version") or ""),
                started_at=started,
                finished_at=finished,
                state=str(data.get("state") or ""),
                counters=dict(data.get("counters") or {}),
                output_path=str(data.get("output_path") or ""),
                csv_basename=csv_base,
                duration_sec=duration,
                source_root=str(tele_root),
            )
            key = (hostname.casefold(), run_id)
            prev = by_key.get(key)
            if prev is None:
                by_key[key] = run
                continue
            prev_fin = prev.finished_at or prev.started_at
            new_fin = run.finished_at or run.started_at
            if prev_fin and new_fin and new_fin >= prev_fin:
                by_key[key] = run

    runs = list(by_key.values())
    runs.sort(key=lambda r: (r.finished_at or r.started_at or since, r.hostname))
    return runs


def _summarize_nc_complete(path: Path) -> dict[str, int]:
    out = {"SUCCESS": 0, "FAIL": 0, "INCOMPLETE": 0, "missing_loan_id": 0, "rows": 0}
    if not path.is_file():
        return out
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return out
    reader = csv.DictReader(text.splitlines())
    for row in reader:
        out["rows"] += 1
        status = str(row.get("status") or "").upper()
        if status in out:
            out[status] += 1
        lid = str(row.get("loan_id") or "").strip()
        if not lid or lid == LOAN_ID_ERROR_TOKEN:
            out["missing_loan_id"] += 1
    return out


def _count_fixes_rows(complete_path: Path) -> int | None:
    stem = complete_path.stem
    if stem.endswith("_Complete"):
        stem = stem[: -len("_Complete")]
    fixes = complete_path.with_name(f"{stem}_Fixes.xlsx")
    if not fixes.is_file():
        fixes = complete_path.with_name(f"{stem}_Fixes.csv")
    if not fixes.is_file():
        return None
    if fixes.suffix.lower() == ".csv":
        try:
            with fixes.open(encoding="utf-8-sig", newline="") as handle:
                return max(0, sum(1 for _ in csv.DictReader(handle)))
        except OSError:
            return None
    try:
        import openpyxl  # noqa: PLC0415

        wb = openpyxl.load_workbook(fixes, read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is None:
                return None
            return max(0, ws.max_row - 1)
        finally:
            wb.close()
    except Exception:
        return None


def enrich_run_outcomes(runs: list[RunManifest]) -> None:
    for run in runs:
        out = str(run.output_path or "").strip()
        if not out:
            continue
        path = Path(out)
        if run.bot_id == NC_BOT_ID and path.suffix.lower() == ".csv":
            run.outcomes = _summarize_nc_complete(path)
        run.fixes_rows = _count_fixes_rows(path) if path.is_file() else None


def patch_notes_in_window(since: datetime, until: datetime, hub: Path | None = None) -> list[dict]:
    path = (hub or hub_root()) / "command_center" / "patch_notes.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    releases = data.get("releases") or []
    picked: list[dict] = []
    for rel in releases:
        if not isinstance(rel, dict):
            continue
        rel_date = str(rel.get("date") or "").strip()
        rel_dt = _parse_iso_dt(f"{rel_date}T12:00:00") if rel_date else None
        rel_id = str(rel.get("id") or "")
        id_match = re.match(r"^(\d{8})T", rel_id)
        id_dt = None
        if id_match:
            chunk = id_match.group(1)
            try:
                id_dt = datetime.strptime(chunk, "%Y%m%d").replace(
                    hour=12, tzinfo=datetime.now().astimezone().tzinfo
                )
            except ValueError:
                id_dt = None
        anchor = rel_dt or id_dt
        if anchor is None:
            continue
        # A release only carries a date, so it counts when ANY part of that day falls in
        # the window. Anchoring at 12:00 hid this morning's releases from a digest run
        # before noon (and failed the test every morning).
        day_start = anchor.replace(hour=0, minute=0, second=0, microsecond=0)
        day_end = day_start + timedelta(days=1)
        if day_start <= until and day_end > since:
            picked.append(rel)
    return picked


def read_heartbeats(hub: Path | None = None) -> dict[str, dict]:
    """Latest heartbeat row per hostname from fleet JSON files."""
    by_host: dict[str, dict] = {}
    now = datetime.now(timezone.utc)

    for fleet_dir in fleet_heartbeat_dirs(hub):
        for path in fleet_dir.glob("*.json"):
            if is_fleet_conflict_hostname(path.stem):
                continue
            data = read_json(path)
            host = str(data.get("hostname") or path.stem).strip()
            seen_at = _parse_iso_dt(str(data.get("seen_at") or ""))
            if not host or seen_at is None:
                continue
            prev = by_host.get(host.casefold())
            if prev:
                prev_seen = _parse_iso_dt(str(prev.get("seen_at") or ""))
                if prev_seen and prev_seen >= seen_at:
                    continue
            age = (now - seen_at.astimezone(timezone.utc)).total_seconds()
            data["_age_sec"] = age
            data["_online"] = age <= OFFLINE_AFTER_SEC
            by_host[host.casefold()] = data
    return by_host


def _counter_int(counters: dict[str, Any], *keys: str) -> int:
    for key in keys:
        val = counters.get(key)
        if isinstance(val, (int, float)):
            return int(val)
    return 0


def _format_counters(counters: dict[str, Any], limit: int = 4) -> str:
    if not counters:
        return "—"
    skip = {"Workers", "Workers Max"}
    parts: list[str] = []
    for key, val in counters.items():
        if key in skip:
            continue
        if isinstance(val, (int, float)):
            parts.append(f"{key}: {int(val)}")
        if len(parts) >= limit:
            break
    return ", ".join(parts) if parts else "—"


def _duration_label(sec: float | None) -> str:
    if sec is None:
        return "—"
    mins, s = divmod(int(sec), 60)
    if mins >= 60:
        h, mins = divmod(mins, 60)
        return f"{h}h {mins}m"
    if mins:
        return f"{mins}m {s}s"
    return f"{s}s"


def _latest_run_per_host(runs: list[RunManifest]) -> dict[str, RunManifest]:
    best: dict[str, RunManifest] = {}
    for run in runs:
        key = run.hostname.casefold()
        prev = best.get(key)
        if prev is None:
            best[key] = run
            continue
        prev_t = prev.finished_at or prev.started_at
        new_t = run.finished_at or run.started_at
        if prev_t and new_t and new_t >= prev_t:
            best[key] = run
    return best


def _telemetry_hostnames(hub: Path | None = None) -> set[str]:
    hosts: set[str] = set()
    for tele_root in telemetry_search_roots(hub):
        for child in tele_root.iterdir():
            if child.is_dir() and not is_fleet_conflict_hostname(child.name):
                hosts.add(child.name)
    return hosts


def build_digest(
    *,
    hours: float = 24.0,
    activity_hours: float = 168.0,
    hub: Path | None = None,
) -> tuple[str, str, DigestMeta]:
    base = hub or hub_root()
    until = datetime.now().astimezone()
    since_ship = until - timedelta(hours=max(0.25, hours))
    since_activity = until - timedelta(hours=max(hours, activity_hours))

    runs = discover_telemetry_manifests(since_activity, until, hub=base)
    enrich_run_outcomes(runs)
    ships = patch_notes_in_window(since_ship, until, hub=base)
    heartbeats = read_heartbeats(hub=base)

    hosts_in_runs = sorted({r.hostname for r in runs})
    rows_attempted = sum(_counter_int(r.counters, "Attempted", "Input rows", "Total") for r in runs)

    registry_hosts = {h.casefold() for h in heartbeats}
    hosts_stale: list[str] = []
    blind: list[str] = []
    for host_key, hb in heartbeats.items():
        name = str(hb.get("hostname") or host_key)
        age = float(hb.get("_age_sec") or 999999)
        if age > 86400:
            hosts_stale.append(name)

    tele_hosts = _telemetry_hostnames(base)
    latest_any = _latest_run_per_host(
        discover_telemetry_manifests(until - timedelta(days=90), until, hub=base)
    )
    for host, person in KNOWN_FLEET_HOSTS.items():
        if host not in hosts_in_runs and host in tele_hosts:
            last = latest_any.get(host.casefold())
            if last:
                when = (last.finished_at or last.started_at or until).strftime("%b %d")
                blind.append(
                    f"{person} ({host}): nothing in the last {activity_hours:g}h on synced telemetry; "
                    f"last synced run was {when} — {last.bot_name} on {last.csv_basename or 'unknown file'}. "
                    "If they ran more recently, Fleet/Telemetry is not syncing from their PC to this copy."
                )
            elif host == "OPS-PC":
                blind.append(
                    f"{person} ({host}): no synced telemetry folder updates visible here (Owner share vs Data Shared Drive)."
                )

    meta = DigestMeta(
        generated_at=until,
        window_start=since_ship,
        window_end=until,
        hours=hours,
        activity_hours=activity_hours,
        activity_start=since_activity,
        run_count=len(runs),
        rows_attempted=rows_attempted,
        telemetry_roots=[str(p) for p in telemetry_search_roots(base)],
        hosts_seen=hosts_in_runs,
        hosts_stale=sorted(set(hosts_stale)),
        blind_spots=sorted(set(blind)),
    )

    plain = _build_plain(runs, ships, heartbeats, meta, base)
    html = _build_html(runs, ships, heartbeats, meta, base)
    odoo_html = _build_odoo_html(ships, meta, base)
    odoo_plain = _build_odoo_plain(ships, meta, base)
    return plain, html, odoo_html, odoo_plain, meta


def _work_by_bot_html(runs: list[RunManifest]) -> str:
    if not runs:
        return "<li>(no runs)</li>"
    by_bot: dict[str, list[RunManifest]] = defaultdict(list)
    for r in runs:
        by_bot[r.bot_id or r.bot_name].append(r)
    items: list[str] = []
    for bot_id in sorted(by_bot, key=lambda k: by_bot[k][0].bot_name.lower()):
        bot_runs = by_bot[bot_id]
        name = escape(bot_runs[0].bot_name)
        detail = escape(_format_counters(bot_runs[0].counters))
        items.append(f"<li><strong>{name}</strong> — {len(bot_runs)} run(s); {detail}</li>")
    return "".join(items)


_HOST_LABELS: dict[str, str] = {
    "HUB-PC": "Owner's PC",
    "PRIV-PC3": "Operator C's PC (PRIV-PC3)",
    "PC-02": "Operator B's PC (PC-02)",
    "OPS-PC": "Ops Lead's PC (OPS-PC)",
    "PRIV-PC4": "Operator D's PC (PRIV-PC4)",
}


def _host_label(hostname: str, heartbeats: dict[str, dict]) -> str:
    hb = heartbeats.get(hostname.casefold(), {})
    user = str(hb.get("user") or "").strip()
    if user:
        first = user.split("@")[0].replace(".", " ").strip()
        return f"{first} ({hostname})"
    return _HOST_LABELS.get(hostname, hostname)


def _run_story(run: RunManifest, heartbeats: dict[str, dict]) -> str:
    rows = _counter_int(run.counters, "Attempted", "Input rows", "Total")
    who = _host_label(run.hostname, heartbeats)
    file = run.csv_basename or "an input file"
    parts = [f"{who} ran {run.bot_name} on {file}"]
    if rows:
        parts.append(f"{rows} row(s)")
    if run.duration_sec and run.duration_sec >= 60:
        parts.append(f"about {_duration_label(run.duration_sec)}")
    line = " — ".join(parts[:2])
    if len(parts) > 2:
        line += f" ({parts[2]})"
    line += "."
    if run.outcomes and run.outcomes.get("rows"):
        s = int(run.outcomes.get("SUCCESS", 0))
        f = int(run.outcomes.get("FAIL", 0))
        inc = int(run.outcomes.get("INCOMPLETE", 0))
        miss = int(run.outcomes.get("missing_loan_id", 0))
        result = f"Outcome: {s} success"
        if f:
            result += f", {f} failed"
        if inc:
            result += f", {inc} incomplete"
        if miss:
            result += f", {miss} missing loan ID"
        line += " " + result + "."
    elif run.bot_id == NC_BOT_ID and rows and not run.outcomes:
        line += " (Finished file not on this PC for row-level results.)"
    upload = _counter_int(run.counters, "Uploaded")
    captured = _counter_int(run.counters, "Captured")
    if upload:
        line += f" {upload} uploaded."
    if captured:
        line += f" {captured} payments captured."
    return line


def _version_key(version: str) -> tuple:
    parts: list[int] = []
    for chunk in re.split(r"[.\-]", str(version or "0")):
        if chunk.isdigit():
            parts.append(int(chunk))
        else:
            break
    return tuple(parts or (0,))


def _skip_ship_item(item: dict) -> bool:
    summary = str(item.get("summary") or "").strip()
    if not summary:
        return True
    low = summary.lower()
    if low.startswith("published v"):
        return True
    if "fleet daily digest" in low or "fleet digest" in low:
        return True
    if "plain-english summary section" in low:
        return True
    if "blog-style release notes" in low:
        return True
    return False


def _operator_facing_change(summary: str, *, bot_id: str | None, is_hub: bool) -> str:
    """Turn patch-note engineer text into operator/blog language."""
    text = summary.strip()
    if not text:
        return ""

    blog_map: list[tuple[str, str]] = [
        (
            "QoL-N43",
            "After a conversion batch finishes, the bot logs into PrivateCompany2 one more time and searches for "
            "loan IDs on any row that converted but never got an ID (including a stricter check on Home policies). "
            "Those IDs are written to the Complete file before it is copied to your Desktop.",
        ),
        (
            "QoL-N42",
            "Rows with bad payment info, mileage over the cap, or other fixable problems are skipped before "
            "Chrome opens PrivateCompany2. They show as FAIL on the Fixes sheet instead of blocking Start for the whole file.",
        ),
        (
            "CK-8",
            "Loan ID on the export is verified against PrivateCompany2 financing data (digits only). If the first read fails, "
            "the bot reloads the Financing tab and tries again instead of copying the CSV loan ID when verification failed.",
        ),
        (
            "Fleet telemetry",
            "The Computers panel and remote run view should stay in sync more reliably: fleet files save locally first, "
            "heartbeats no longer block remote commands, and stale/offline states are labeled more clearly.",
        ),
        (
            "run_analysis",
            "Collection Cron and Loan Mod can send their results email again after a run (fix for an instant crash on finish).",
        ),
        (
            "QoL-N27",
            "Store 2 and Store 3 dealer routing reads the Dealer column on each CSV row so mixed-dealer files route correctly.",
        ),
        (
            "privatecompany2_store removed",
            "Collection Cron and Loan Mod no longer use a Store 2/3 toggle in the drawer — dealer comes from each row.",
        ),
        (
            "end-of-run loan ID sweep",
            "After a conversion batch finishes, the bot logs into PrivateCompany2 one more time and searches for "
            "loan IDs on any row that converted but never got an ID (including a stricter check on Home policies). "
            "Those IDs are written to the Complete file before it is copied to your Desktop.",
        ),
        (
            "preflight",
            "Bad rows (payment, mileage, fixable data problems) are filtered before Chrome opens so the rest of the file can still run.",
        ),
    ]
    for needle, rewrite in blog_map:
        if needle.lower() in text.lower():
            return rewrite

    if is_hub:
        if "Framework finish email" in text:
            return blog_map[4][1]
        cleaned = re.sub(r"\s+", " ", text).strip()
        cleaned = re.sub(r"\([^)]*python[^)]*\)", "", cleaned, flags=re.I).strip()
        if len(cleaned) > 280:
            cleaned = cleaned[:277].rstrip() + "..."
        return cleaned

    cleaned = text
    for prefix in ("QoL-N43:", "QoL-N42:", "CK-8:", "QoL-N27:"):
        cleaned = cleaned.replace(prefix, "")
    cleaned = re.sub(r"\bQoL-[A-Za-z0-9]+\b:?\s*", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = cleaned.replace(" — ", ". ")
    if len(cleaned) > 320:
        cleaned = cleaned[:317].rstrip() + "..."
    return cleaned


def collect_blog_groups(ships: list[dict]) -> list[BlogGroup]:
    """Group patch-note items by hub vs bot; dedupe change text; track latest version."""
    groups: dict[str, BlogGroup] = {}
    order: list[str] = []

    for rel in reversed(ships):
        for item in rel.get("items") or []:
            if not isinstance(item, dict) or _skip_ship_item(item):
                continue
            is_hub = str(item.get("target") or "") == "hub"
            if is_hub:
                key = "command-center"
                display = "Command Center"
            else:
                key = str(item.get("bot_id") or item.get("bot_name") or "bot").strip()
                display = str(item.get("bot_name") or key)
            version = str(item.get("version") or "").strip()
            change = _operator_facing_change(
                str(item.get("summary") or ""),
                bot_id=None if is_hub else key,
                is_hub=is_hub,
            )
            if not change:
                continue
            if key not in groups:
                groups[key] = BlogGroup(
                    key=key,
                    display_name=display,
                    latest_version=version,
                    changes=[],
                    is_hub=is_hub,
                )
                order.append(key)
            grp = groups[key]
            if version and _version_key(version) >= _version_key(grp.latest_version):
                grp.latest_version = version
            if change not in grp.changes:
                grp.changes.append(change)

    hub_first = [k for k in order if k == "command-center"]
    bots = sorted([k for k in order if k != "command-center"], key=lambda k: groups[k].display_name.lower())
    return [groups[k] for k in hub_first + bots]


_BLOG_PROSE_MAX_CHANGES = 5


def _blog_product_names(groups: list[BlogGroup]) -> str:
    names = [g.display_name for g in groups]
    if not names:
        return "the fleet"
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _blog_lead_paragraph(groups: list[BlogGroup], meta: DigestMeta, hub: Path) -> str:
    if not groups:
        return (
            f"No bot or Command Center releases were logged in patch notes in the last {meta.hours:g} hours. "
            f"The hub is still on Command Center v{cc_version(hub)}."
        )
    window = f"{meta.window_start.strftime('%B %d')}–{meta.window_end.strftime('%B %d, %Y')}"
    return (
        f"Hi team — here is a quick recap of bot and hub changes ({window}). "
        f"We updated {_blog_product_names(groups)}. "
        "Everything below is in plain English: what changed and what you might notice on the next run. "
        f"When OneDrive finishes syncing, restart Command Center (currently v{cc_version(hub)} on the hub) "
        "so your PC picks up the latest bot folders."
    )


def _blog_closing_paragraph() -> str:
    return (
        "That is the highlight reel for this window. "
        "If something looks off after sync, reply in Discuss with the bot name and your input file — "
        "we can trace it from patch notes on the hub."
    )


def _sentenceize(change: str) -> str:
    text = re.sub(r"\s+", " ", (change or "").strip())
    if not text:
        return ""
    if text[-1] not in ".!?":
        text += "."
    return text


def _blog_prose_for_group(grp: BlogGroup) -> str:
    """Turn deduped patch bullets into a short blog paragraph."""
    changes = [_sentenceize(c) for c in grp.changes if str(c or "").strip()]
    changes = [c for c in changes if c]
    if not changes:
        return "Updates were logged for this product; see the hub patch notes for detail."
    blurb = ""
    if not grp.is_hub and grp.key:
        blurb = plain_description_for(grp.key, "").strip()
    lead_bits: list[str] = []
    if blurb:
        lead_bits.append(_sentenceize(blurb))
    elif grp.is_hub:
        lead_bits.append(f"{grp.display_name} hub updates in this window.")
    shown = changes[:_BLOG_PROSE_MAX_CHANGES]
    body = " ".join(shown)
    if len(changes) > _BLOG_PROSE_MAX_CHANGES:
        body += f" ({len(changes) - _BLOG_PROSE_MAX_CHANGES} more items shipped in the same period.)"
    lead_bits.append(body)
    return " ".join(lead_bits)


def _build_blog_section(ships: list[dict], meta: DigestMeta, hub: Path) -> list[str]:
    lines: list[str] = []
    start = meta.window_start.strftime("%b %d")
    end = meta.window_end.strftime("%b %d, %Y")
    lines.append(f"WHAT'S NEW ({meta.hours:g}h · {start}–{end})")
    lines.append("")
    lines.append(
        "Plain-language summary of bot and Command Center changes logged on the admin hub "
        f"(Command Center v{cc_version(hub)} here). "
        "To pick up updates on your PC: wait for OneDrive to finish syncing, then close and reopen Command Center."
    )
    lines.append("")

    groups = collect_blog_groups(ships)
    if not groups:
        lines.append("No bot or Command Center updates were recorded in patch notes for this time window.")
        lines.append("")
        return lines

    for grp in groups:
        ver = f" v{grp.latest_version}" if grp.latest_version else ""
        lines.append(f"{'—' * 12} {grp.display_name}{ver} {'—' * 12}")
        if not grp.is_hub and grp.key:
            blurb = plain_description_for(grp.key, "")
            if blurb:
                lines.append(f"In one sentence: {blurb}")
                lines.append("")
        for change in grp.changes:
            lines.append(f"  • {change}")
        lines.append("")

    return lines


def _release_day_label(rel: dict) -> str:
    raw = str(rel.get("date") or "").strip()
    if not raw:
        return "This period"
    try:
        return datetime.strptime(raw, "%Y-%m-%d").strftime("%b %d, %Y")
    except ValueError:
        return raw


def _friendly_product_name(item: dict) -> str:
    if str(item.get("target") or "") == "hub":
        return "Command Center"
    name = str(item.get("bot_name") or item.get("bot_id") or "Bot").strip()
    aliases = {
        "NEW CONVERSION BOT": "Conversion bot (Home & Auto)",
        "CLARK KENT BOT": "Clark Kent (PrivateCompany3 export)",
    }
    return aliases.get(name.upper(), name)


def _build_human_ships_section(ships: list[dict], meta: DigestMeta) -> list[str]:
    """Chronological ship list in operator language (newest release first)."""
    lines: list[str] = [
        f"SHIPPED ({meta.hours:g}h · quick list)",
        "",
        "Every release in this window, newest first — same story as above, one entry per ship.",
        "",
    ]
    seen: set[str] = set()
    any_item = False
    for rel in reversed(ships):
        day = _release_day_label(rel)
        for item in rel.get("items") or []:
            if not isinstance(item, dict) or _skip_ship_item(item):
                continue
            is_hub = str(item.get("target") or "") == "hub"
            bot_id = None if is_hub else str(item.get("bot_id") or "")
            human = _operator_facing_change(
                str(item.get("summary") or ""),
                bot_id=bot_id,
                is_hub=is_hub,
            )
            if not human:
                continue
            dedupe_key = f"{item.get('target')}|{item.get('bot_id')}|{human}"
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            any_item = True
            name = _friendly_product_name(item)
            ver = str(item.get("version") or "").strip()
            ver_txt = f" v{ver}" if ver else ""
            lines.append(f"  • {day} — {name}{ver_txt}")
            lines.append(f"    {human}")
            lines.append("")
    if not any_item:
        lines.append("  No releases were logged in patch notes for this window.")
        lines.append("")
    return lines


def _brief_activity_snapshot(
    runs: list[RunManifest],
    meta: DigestMeta,
    heartbeats: dict[str, dict],
) -> list[str]:
    act_days = meta.activity_hours / 24.0
    lines: list[str] = [
        f"WHO RAN WHAT (last {act_days:g} days · synced fleet telemetry on this PC only)",
        "",
    ]
    if not runs:
        lines.append("No runs appeared in fleet telemetry for this period on the copy we can read.")
    else:
        by_bot: dict[str, int] = defaultdict(int)
        for r in runs:
            by_bot[r.bot_name] += 1
        tops = sorted(by_bot.items(), key=lambda x: (-x[1], x[0]))[:3]
        top_txt = ", ".join(f"{n} ({c})" for n, c in tops)
        lines.append(
            f"{meta.run_count} runs on {len(meta.hosts_seen)} machine(s), about {meta.rows_attempted:,} rows touched. "
            f"Busiest: {top_txt}."
        )
        lines.append("")

        by_host: dict[str, list[RunManifest]] = defaultdict(list)
        for r in runs:
            by_host[r.hostname].append(r)
        for host in sorted(by_host, key=lambda h: (_host_label(h, heartbeats).lower())):
            person = KNOWN_FLEET_HOSTS.get(host, _host_label(host, heartbeats))
            host_runs = sorted(
                by_host[host],
                key=lambda r: r.finished_at or r.started_at or meta.activity_start,
            )
            lines.append(f"{person} — {len(host_runs)} run(s):")
            for r in host_runs:
                lines.append(f"  • {_run_story(r, heartbeats)}")
            last = host_runs[-1]
            last_t = last.finished_at or last.started_at
            if last_t and (meta.generated_at - last_t).total_seconds() > 72 * 3600:
                lines.append(
                    f"  Note: Last synced run here was {last_t.strftime('%b %d %Y')}. "
                    "If they worked after that, Fleet/Telemetry has not updated on this PC yet."
                )
            lines.append("")

    if meta.blind_spots:
        lines.append("Sync gaps (important):")
        for note in meta.blind_spots:
            lines.append(f"  • {note}")
        lines.append("")
    return lines


def _ships_plain_bullets(ships: list[dict], max_items: int = 8) -> list[str]:
    """Short plain-English ship lines (deduped)."""
    seen: set[str] = set()
    out: list[str] = []
    for rel in ships:
        for item in rel.get("items") or []:
            if not isinstance(item, dict):
                continue
            summary = str(item.get("summary") or "").strip()
            if not summary or summary in seen:
                continue
            if summary.lower().startswith("published v"):
                continue
            seen.add(summary)
            if item.get("target") == "hub":
                label = f"Command Center {item.get('version', '')}".strip()
            else:
                label = str(item.get("bot_name") or "Bot")
            plain = summary
            for jargon, repl in (
                ("QoL-N43:", "Conversion bot:"),
                ("QoL-N42:", "Conversion bot:"),
                ("CK-8:", "Clark Kent bot:"),
                ("run_analysis kwarg", "finish email fix"),
            ):
                plain = plain.replace(jargon, repl)
            if len(plain) > 220:
                plain = plain[:217].rstrip() + "..."
            out.append(f"- {label}: {plain}")
            if len(out) >= max_items:
                return out
    return out


def _build_plain_english(
    ships: list[dict],
    meta: DigestMeta,
    hub: Path,
) -> list[str]:
    lines: list[str] = []
    lines.extend(_build_blog_section(ships, meta, hub))
    lines.extend(_build_human_ships_section(ships, meta))
    return lines


def _executive_summary(runs: list[RunManifest], meta: DigestMeta, ships: list[dict]) -> str:
    if not runs:
        return (
            f"No fleet telemetry runs in the last {meta.hours:g}h on this machine's visible Fleet/Telemetry trees."
        )
    by_bot: dict[str, int] = defaultdict(int)
    for r in runs:
        by_bot[r.bot_name or r.bot_id] += 1
    top = sorted(by_bot.items(), key=lambda x: (-x[1], x[0]))[:3]
    top_txt = ", ".join(f"{name} ({n})" for name, n in top)
    ship_note = f" Ships in window: {len(ships)} patch-note release(s)." if ships else ""
    return (
        f"{meta.run_count} run(s) across {len(meta.hosts_seen)} host(s); ~{meta.rows_attempted:,} rows attempted. "
        f"Top bots: {top_txt}.{ship_note}"
    )


def _build_plain(
    runs: list[RunManifest],
    ships: list[dict],
    heartbeats: dict[str, dict],
    meta: DigestMeta,
    hub: Path,
) -> str:
    groups = collect_blog_groups(ships)
    subj = f"What's new in the bots — last {meta.hours:g} hours ({len(groups)} products updated)"
    lines: list[str] = [f"Subject: {subj}", ""]

    lines.extend(_build_plain_english(ships, meta, hub))
    return "\n".join(lines)


def _digest_intro_blurb(ships: list[dict], meta: DigestMeta, hub: Path) -> str:
    blog = collect_blog_groups(ships)
    if blog:
        names = ", ".join(
            g.display_name + (f" v{g.latest_version}" if g.latest_version else "") for g in blog[:5]
        )
        extra = f" (+{len(blog) - 5} more)" if len(blog) > 5 else ""
        return (
            f"Updates this period: {names}{extra}. "
            f"Hub copy: Command Center v{cc_version(hub)}. "
            "Sync OneDrive and restart Command Center to use new versions."
        )
    return (
        f"No patch-note releases in the last {meta.hours:g}h. "
        f"Hub Command Center v{cc_version(hub)}."
    )


def _digest_blog_html(ships: list[dict]) -> str:
    blog_groups = collect_blog_groups(ships)
    blog_blocks: list[str] = []
    for grp in blog_groups:
        ver = escape(f" v{grp.latest_version}" if grp.latest_version else "")
        prose = escape(_blog_prose_for_group(grp))
        blog_blocks.append(
            f"<div style=\"margin:0 0 22px 0;padding-bottom:18px;border-bottom:1px solid #e2e8f0;\">"
            f"<div style=\"font-weight:700;color:{_EMAIL_HEADER_INK};font-size:15px;margin-bottom:8px;\">"
            f"{escape(grp.display_name)}{ver}</div>"
            f"<p style=\"margin:0;font-size:13px;line-height:1.65;color:#334155;\">{prose}</p></div>"
        )
    return (
        "".join(blog_blocks)
        if blog_blocks
        else "<p style=\"font-size:13px;color:#334155;\">No updates in patch notes for this window.</p>"
    )


def _digest_ships_html(ships: list[dict]) -> str:
    ship_blocks: list[str] = []
    seen_html: set[str] = set()
    for rel in reversed(ships):
        day = escape(_release_day_label(rel))
        for item in rel.get("items") or []:
            if not isinstance(item, dict) or _skip_ship_item(item):
                continue
            is_hub = str(item.get("target") or "") == "hub"
            bot_id = None if is_hub else str(item.get("bot_id") or "")
            human = _operator_facing_change(
                str(item.get("summary") or ""),
                bot_id=bot_id,
                is_hub=is_hub,
            )
            if not human:
                continue
            key = f"{item.get('target')}|{item.get('bot_id')}|{human}"
            if key in seen_html:
                continue
            seen_html.add(key)
            name = escape(_friendly_product_name(item))
            ver = str(item.get("version") or "").strip()
            ver_txt = escape(f" v{ver}" if ver else "")
            ship_blocks.append(
                f"<li style=\"margin-bottom:14px;\"><strong>{day} — {name}{ver_txt}</strong><br>"
                f"<span style=\"color:#334155;\">{escape(human)}</span></li>"
            )
    return (
        f"<ul style=\"margin:10px 0 0 18px;padding:0;font-size:13px;line-height:1.55;\">{''.join(ship_blocks)}</ul>"
        if ship_blocks
        else "<p style=\"font-size:13px;color:#334155;\">No releases in this window.</p>"
    )


@dataclass
class _OdooSection:
    heading: str
    bullets: list[str]


def _odoo_whats_new_sections(ships: list[dict]) -> list[_OdooSection]:
    sections: list[_OdooSection] = []
    for grp in collect_blog_groups(ships):
        ver = f" v{grp.latest_version}" if grp.latest_version else ""
        sections.append(_OdooSection(f"{grp.display_name}{ver}", list(grp.changes)))
    return sections


def _odoo_shipped_sections(ships: list[dict]) -> list[_OdooSection]:
    """One bullet per release (newest first), heading = date + product."""
    sections: list[_OdooSection] = []
    seen: set[str] = set()
    for rel in reversed(ships):
        day = _release_day_label(rel)
        for item in rel.get("items") or []:
            if not isinstance(item, dict) or _skip_ship_item(item):
                continue
            is_hub = str(item.get("target") or "") == "hub"
            bot_id = None if is_hub else str(item.get("bot_id") or "")
            human = _operator_facing_change(
                str(item.get("summary") or ""),
                bot_id=bot_id,
                is_hub=is_hub,
            )
            if not human:
                continue
            dedupe_key = f"{item.get('target')}|{item.get('bot_id')}|{human}"
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            name = _friendly_product_name(item)
            ver = str(item.get("version") or "").strip()
            ver_txt = f" v{ver}" if ver else ""
            sections.append(_OdooSection(f"{day} — {name}{ver_txt}", [human]))
    return sections


def _odoo_join_blocks(blocks: list[str]) -> str:
    """Blank line between blocks — Odoo Discuss treats single newlines as spaces."""
    cleaned = [b.strip() for b in blocks if b and b.strip()]
    return "\n\n".join(cleaned)


def _build_odoo_plain(ships: list[dict], meta: DigestMeta, hub: Path) -> str:
    """Plain text blog post for Odoo Discuss (double-spaced paragraphs)."""
    groups = collect_blog_groups(ships)
    title = f"What's new in the bots — last {meta.hours:g} hours"
    subtitle = (
        f"{meta.window_start.strftime('%b %d')}–{meta.window_end.strftime('%b %d, %Y')} · "
        f"{len(groups)} product(s) updated"
    )
    blocks: list[str] = [title, subtitle, _blog_lead_paragraph(groups, meta, hub)]
    for grp in groups:
        ver = f" v{grp.latest_version}" if grp.latest_version else ""
        blocks.append(f"{grp.display_name}{ver}")
        blocks.append(_blog_prose_for_group(grp))
    blocks.append(_blog_closing_paragraph())
    return _odoo_join_blocks(blocks)


def _build_odoo_html(ships: list[dict], meta: DigestMeta, hub: Path) -> str:
    """Minimal HTML Odoo usually keeps: only p, strong, br — no lists, divs, or styles."""
    groups = collect_blog_groups(ships)
    title = f"What's new in the bots — last {meta.hours:g} hours"
    subtitle = (
        f"{meta.window_start.strftime('%b %d')}–{meta.window_end.strftime('%b %d, %Y')} · "
        f"{len(groups)} product(s) updated"
    )
    lead = _blog_lead_paragraph(groups, meta, hub)
    parts: list[str] = [
        "<!DOCTYPE html>",
        '<html><head><meta charset="utf-8"></head><body>',
        "<!-- Odoo: copy from browser (Ctrl+A/C) OR use fleet_digest_odoo.txt in Discuss. -->",
        f"<p><strong>{escape(title)}</strong></p>",
        f"<p>{escape(subtitle)}</p>",
        f"<p>{escape(lead)}</p>",
    ]
    for grp in groups:
        ver = f" v{grp.latest_version}" if grp.latest_version else ""
        parts.append(f"<p><strong>{escape(grp.display_name)}{escape(ver)}</strong></p>")
        parts.append(f"<p>{escape(_blog_prose_for_group(grp))}</p>")
    parts.append(f"<p>{escape(_blog_closing_paragraph())}</p>")
    parts.append("</body></html>")
    return "\n".join(parts)


def _copy_text_to_clipboard(text: str) -> bool:
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:
        return False


def _build_html(
    runs: list[RunManifest],
    ships: list[dict],
    heartbeats: dict[str, dict],
    meta: DigestMeta,
    hub: Path,
) -> str:
    blog_groups = collect_blog_groups(ships)
    title = f"What's new in the bots · {meta.hours:g}h · {len(blog_groups)} product(s) updated"
    when = meta.generated_at.strftime("%Y-%m-%d %I:%M %p %Z")
    lead = _blog_lead_paragraph(blog_groups, meta, hub)
    blog_html = _digest_blog_html(ships)

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:transparent;font-family:{_CC_FONT};">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:960px;margin:0 auto;background:#ffffff;border-radius:10px;
                border:1px solid {_EMAIL_CARD_BORDER};overflow:hidden;
                box-shadow:0 8px 24px rgba(15,23,42,0.12);">
    <tr><td style="background:{_EMAIL_HEADER_BG};padding:20px 24px;border-bottom:1px solid {_EMAIL_CARD_BORDER};">
      <div style="font-size:1.15rem;font-weight:700;color:{_EMAIL_HEADER_INK};">{escape(title)}</div>
      <div style="font-size:0.78rem;color:{_EMAIL_HEADER_MUTED};margin-top:6px;">
        {escape(meta.window_start.strftime("%Y-%m-%d %H:%M"))} → {escape(meta.window_end.strftime("%Y-%m-%d %H:%M"))} · Generated {escape(when)}
      </div>
    </td></tr>
    <tr><td style="padding:20px 24px 24px;background:#ffffff;">
      <div style="font-size:13px;line-height:1.65;color:#334155;margin-bottom:18px;">{escape(lead)}</div>
      <div style="font-size:11px;font-weight:700;letter-spacing:0.06em;text-transform:uppercase;color:#64748b;">Updates</div>
      <div style="margin-top:12px;">{blog_html}</div>
      <div style="margin-top:22px;font-size:12px;line-height:1.55;color:#64748b;font-style:italic;">{escape(_blog_closing_paragraph())}</div>
    </td></tr>
  </table>
</body></html>"""


def _windows_shell_desktop() -> Path | None:
    """Folder Windows uses for Desktop (often OneDrive-redirected)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # CSIDL_DESKTOP = 0
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0, None, 0, buf) != 0:
            return None
        path = Path(buf.value)
        return path if path.is_dir() else None
    except Exception:
        return None


def main() -> int:
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--hours",
        type=float,
        default=24.0,
        help="Patch-note / what's-new window in hours (default 24)",
    )
    parser.add_argument(
        "--activity-hours",
        type=float,
        default=168.0,
        help="Legacy telemetry window for --json stats only (default 168 = 7 days)",
    )
    parser.add_argument("--hub-root", type=Path, default=None, help="Hub root override")
    parser.add_argument("--json", action="store_true", help="Print meta JSON to stderr")
    parser.add_argument("--html-out", type=Path, default=None, help="Write HTML to file")
    parser.add_argument("--plain-out", type=Path, default=None, help="Write plain text to file")
    parser.add_argument(
        "--odoo-html-out",
        type=Path,
        default=None,
        help="Write Odoo paste HTML fragment (no email wrapper)",
    )
    parser.add_argument(
        "--odoo-plain-out",
        type=Path,
        default=None,
        help="Write Odoo plain text (double-spaced; best for Discuss)",
    )
    parser.add_argument(
        "--copy-odoo",
        action="store_true",
        help="Copy Odoo plain text to the Windows clipboard after generating",
    )
    parser.add_argument(
        "--write-desktop",
        action="store_true",
        help="Also write odoo.txt, odoo.html, and 24h.html to the Windows Desktop folder (shell path)",
    )
    args = parser.parse_args()

    plain, html, odoo_html, odoo_plain, meta = build_digest(
        hours=args.hours,
        activity_hours=args.activity_hours,
        hub=args.hub_root,
    )
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.write_desktop:
        desk = _windows_shell_desktop()
        if desk:
            args.odoo_plain_out = args.odoo_plain_out or desk / "fleet_digest_odoo.txt"
            args.odoo_html_out = args.odoo_html_out or desk / "fleet_digest_odoo.html"
            args.html_out = args.html_out or desk / "fleet_digest_24h.html"
        else:
            print("Could not resolve Windows Desktop folder.", file=sys.stderr)
    if args.odoo_plain_out and not args.plain_out:
        print(odoo_plain)
    else:
        print(plain)
    if args.plain_out:
        args.plain_out.write_text(plain, encoding="utf-8")
    if args.html_out:
        args.html_out.write_text(html, encoding="utf-8")
    if args.odoo_html_out:
        args.odoo_html_out.write_text(odoo_html, encoding="utf-8")
    if args.odoo_plain_out:
        args.odoo_plain_out.write_text(odoo_plain, encoding="utf-8")
    if args.copy_odoo:
        if _copy_text_to_clipboard(odoo_plain):
            print("Odoo plain digest copied to clipboard.", file=sys.stderr)
        else:
            print("Could not copy to clipboard (tkinter unavailable).", file=sys.stderr)
    if args.json:
        import sys

        payload = {
            "generated_at": meta.generated_at.isoformat(),
            "window_start": meta.window_start.isoformat(),
            "window_end": meta.window_end.isoformat(),
            "run_count": meta.run_count,
            "rows_attempted": meta.rows_attempted,
            "hosts_seen": meta.hosts_seen,
            "blind_spots": meta.blind_spots,
        }
        print(json.dumps(payload, indent=2), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
