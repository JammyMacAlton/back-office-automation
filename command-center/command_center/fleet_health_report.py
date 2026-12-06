"""90-day fleet reliability report: discover runs, classify rows, build email artifacts."""

from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Literal

try:
    from fleet_plain_desc import plain_description_for
    from email_report import (
        _EMAIL_CARD_BORDER,
        _EMAIL_HEADER_BG,
        _EMAIL_HEADER_INK,
        _EMAIL_HEADER_MUTED,
        _CC_FONT,
    )
    from paths import hub_root
    from registry import load_registry
    from run_errors import (
        _is_metal_plans_row,
        _normalize_reason,
        _row_message,
        load_error_rules,
    )
except ImportError:
    from command_center.fleet_plain_desc import plain_description_for  # type: ignore[no-redef]
    from command_center.email_report import (  # type: ignore[no-redef]
        _EMAIL_CARD_BORDER,
        _EMAIL_HEADER_BG,
        _EMAIL_HEADER_INK,
        _EMAIL_HEADER_MUTED,
        _CC_FONT,
    )
    from command_center.paths import hub_root  # type: ignore[no-redef]
    from command_center.registry import load_registry  # type: ignore[no-redef]
    from command_center.run_errors import (  # type: ignore[no-redef]
        _is_metal_plans_row,
        _normalize_reason,
        _row_message,
        load_error_rules,
    )

RowBucket = Literal["success", "expected", "mechanical"]

_SUCCESS_STATUSES = frozenset(
    {
        "success",
        "processed",
        "converted",
        "completed",
        "complete",
        "ok",
        "authorized",
        "approved",
        "applied",
        "removed",
        "paid",
        "collected",
        "succeeded",
    }
)
_EXPECTED_STATUSES = frozenset(
    {
        "skipped",
        "declined",
        "already_paid",
        "already_attempted",
        "escalation_account",
        "insufficient_funds",
        "expired_card",
        "invalid_card",
        "metal_plans",
        "metal plans",
        "duplicate",
        "need_payment",
        "human_kept",
        "service_account_removed",
    }
)
_MECHANICAL_STATUSES = frozenset({"error", "failed", "failure", "partial", "browser_error"})
_EXPECTED_REASON_PREFIXES = ("NO_", "RECENT_", "PAYMENT_ALREADY", "AMOUNT_EXCEEDS")
_EXPECTED_REASON_CODES = frozenset(
    {
        "CARD_INVALID",
        "CARD_EXPIRED",
        "NO_PAYMENT_METHOD",
        "NO_CREDIT_CARD",
        "NO_PAPER_CHECK",
        "PAYMENT_ALREADY_TODAY",
        "RECENT_PAYMENT",
        "RECENT_REFUND",
        "ALREADY_PROCESSED_TODAY",
        "DUPLICATE_GATEWAY",
        "AMOUNT_EXCEEDS_LIMIT",
        "DECLINED",
        "INSUFFICIENT_FUNDS",
    }
)
_AUTH_CRON_FOLDER = "Auth Cron"
_EXPECTED_MESSAGE_NEEDLES = (
    "recording no longer exists",
    "declined by the card",
    "insufficient funds",
    "metal plans only",
    "privatecompany-auto-option-missing",
    "duplicate card of quoteid",
    "same card already applied",
    "transaction already attempted",
    "profile sale",
    "policy not found",
    "not found in privatecompany1",
    "human kept",
    "staff user removed",
)
_MECHANICAL_MESSAGE_NEEDLES = (
    "timeout",
    "timed out",
    "stale element",
    "invalid session",
    "chrome session lost",
    "login failed",
    "browser_error",
    "selenium",
    "could not click",
    "could not find",
    "message:",
    "no such element",
    "connection refused",
)
_ARTIFACT_EXCLUDE_PARTS = (
    "example_",
    "_smoke",
    "template",
    "admin product change test",
    "/test/",
    "\\test\\",
)
_RESULTS_SKIP_DIRS = frozenset({"work log", "fleet", "system"})
# Results folder names that differ from manifest display names.
_RESULTS_FOLDER_ALIASES: dict[str, str] = {
    "clark kent": "Remove Processed Payments Bot",
}
# Same targets as publish_sync.SHARED_DEST / USB_DEST (inlined to avoid import side effects).
_SHARED_PUBLISH_DEST = (
    Path.home()
    / "OneDrive - PrivateCompany"
    / "Desktop"
    / "Data Shared Drive"
    / "New UI for Bot Test"
)
_USB_PUBLISH_DEST = Path("E:/New UI for Bot Test")


def _safe_name(name: str) -> str:
    cleaned = "".join(c if c not in '<>:"/\\|?*' else "_" for c in (name or "").strip())
    return cleaned.strip(" .") or "Unknown"


def _append_data_root(roots: list[Path], seen: set[str], candidate: Path) -> None:
    if not candidate.is_dir():
        return
    try:
        key = str(candidate.resolve()).lower()
    except OSError:
        return
    if key in seen:
        return
    seen.add(key)
    roots.append(candidate)


def _ledger_publish_destinations() -> list[Path]:
    """Publish targets from publish_ledger.json (shared/usb dest paths)."""
    path = hub_root() / "command_center" / "publish_ledger.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    out: list[Path] = []
    for key in ("shared", "usb"):
        entry = data.get(key)
        if not isinstance(entry, dict):
            continue
        dest = str(entry.get("dest") or "").strip()
        if dest:
            out.append(Path(dest))
    return out


def fleet_data_roots() -> list[Path]:
    """Local hub, portable dist, fleet shared publish folder, and USB copy when present."""
    roots: list[Path] = []
    seen: set[str] = set()
    _append_data_root(roots, seen, hub_root())
    dist = hub_root().parent / "dist" / "Command Center"
    _append_data_root(roots, seen, dist)
    _append_data_root(roots, seen, _SHARED_PUBLISH_DEST)
    _append_data_root(roots, seen, _USB_PUBLISH_DEST)
    for candidate in _ledger_publish_destinations():
        _append_data_root(roots, seen, candidate)
    return roots


def artifact_search_roots() -> list[Path]:
    """Every tree that may hold COMPLETE CSVs (hub + nested portable CC beside publish copies)."""
    roots: list[Path] = []
    seen: set[str] = set()
    for hub in fleet_data_roots():
        _append_data_root(roots, seen, hub)
        _append_data_root(roots, seen, hub / "dist" / "Command Center")
    return roots


def work_log_roots() -> list[Path]:
    seen: set[str] = set()
    roots: list[Path] = []
    for hub in artifact_search_roots():
        wl = hub / "Results" / "Work Log"
        _append_data_root(roots, seen, wl)
    return roots


def _results_name_to_folder(entries: list[Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in entries:
        mapping[_safe_name(entry.folder).casefold()] = entry.folder
        manifest_name = str((entry.manifest or {}).get("name") or "")
        if manifest_name:
            mapping[_safe_name(manifest_name).casefold()] = entry.folder
    for alias, folder in _RESULTS_FOLDER_ALIASES.items():
        mapping[alias.casefold()] = folder
    return mapping


def load_runs_in_range_fleet(bot_name: str, start: date, end: date) -> list[dict[str, Any]]:
    """Merge Work Log Run.json packets from every hub root (local + shared publish)."""
    bot_key = _safe_name(bot_name)
    seen_run: set[str] = set()
    runs: list[dict[str, Any]] = []
    for wl_root in work_log_roots():
        bot_dir = wl_root / "Runs" / bot_key
        if not bot_dir.is_dir():
            continue
        for date_dir in sorted(bot_dir.iterdir()):
            if not date_dir.is_dir():
                continue
            try:
                run_date = datetime.strptime(date_dir.name, "%Y-%m-%d").date()
            except ValueError:
                continue
            if run_date < start or run_date > end:
                continue
            for run_folder in date_dir.iterdir():
                if not run_folder.is_dir():
                    continue
                json_path = run_folder / "Run.json"
                if not json_path.is_file():
                    continue
                try:
                    packet = json.loads(json_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(packet, dict):
                    continue
                dedupe = str(packet.get("run_id") or "").strip() or f"{date_dir.name}/{run_folder.name}"
                if dedupe in seen_run:
                    continue
                seen_run.add(dedupe)
                runs.append(packet)
    return runs


def _artifact_dedupe_key(bot_folder: str, path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError:
        size = -1
    return f"{bot_folder}|{path.name.casefold()}|{size}"


def collect_bot_registry() -> list[Any]:
    return load_registry()


@dataclass
class BotHealthStats:
    bot_id: str
    folder: str
    name: str
    version: str
    description: str
    run_count: int = 0
    artifact_count: int = 0
    total_rows: int = 0
    success_rows: int = 0
    expected_rows: int = 0
    mechanical_rows: int = 0
    fix_churn: int = 0
    top_mechanical: list[tuple[str, int]] = field(default_factory=list)
    reliability_pct: float = 0.0
    intent_pct: float = 0.0
    letter_grade: str = "—"

    @property
    def has_enough_data(self) -> bool:
        return self.total_rows >= 50


@dataclass
class FleetHealthReport:
    generated_at: datetime
    window_days: int
    since_date: date
    until_date: date
    bots: list[BotHealthStats]
    hub_root: Path

    @property
    def avg_reliability(self) -> float:
        scored = [b.reliability_pct for b in self.bots if b.has_enough_data]
        if not scored:
            return 0.0
        return round(sum(scored) / len(scored), 1)

    @property
    def total_rows(self) -> int:
        return sum(b.total_rows for b in self.bots)

    @property
    def insufficient_count(self) -> int:
        return sum(1 for b in self.bots if not b.has_enough_data)


def _normalize_status(row: dict[str, str]) -> str:
    return (row.get("Status") or row.get("status") or "").strip().lower().replace(" ", "_")


def _reason_code(row: dict[str, str]) -> str:
    return (
        row.get("reason_code")
        or row.get("Reason Code")
        or row.get("ReasonCode")
        or row.get("reason")
        or ""
    ).strip()


def _normalize_issue_key(row: dict[str, str], bot_folder: str | None) -> str:
    status = _normalize_status(row)
    msg = _row_message(row)
    reason = _reason_code(row)
    if reason:
        return reason
    return _normalize_reason(msg, status)


def _rule_category_expected(bot_folder: str | None, status: str, message: str) -> bool:
    low = (message or "").lower()
    st = (status or "").strip().lower()
    rules = load_error_rules(bot_folder).get("rules") or []
    for rule in rules:
        cat = str(rule.get("category") or "").strip().lower()
        if cat not in {
            "declined",
            "insufficient_funds",
            "expired_card",
            "invalid_card",
            "already_attempted",
            "already_paid",
            "expected",
            "skip",
        }:
            continue
        needle = str(rule.get("match") or "").strip().lower()
        status_filter = str(rule.get("status") or "").strip().lower()
        if status_filter and status_filter != st:
            continue
        if needle and needle in low:
            return True
    return False


def classify_row(row: dict[str, str], bot_folder: str | None = None) -> RowBucket:
    """Classify one result row: success, expected business outcome, or mechanical bot issue."""
    if _is_metal_plans_row(row):
        return "expected"

    status = _normalize_status(row)
    message = _row_message(row)
    msg_low = message.lower()
    reason = _reason_code(row)

    if status in _SUCCESS_STATUSES:
        return "success"

    if status in _EXPECTED_STATUSES:
        return "expected"

    if reason:
        upper = reason.upper()
        if upper in _EXPECTED_REASON_CODES:
            return "expected"
        if any(upper.startswith(p) for p in _EXPECTED_REASON_PREFIXES):
            return "expected"
        if upper in {"BROWSER_ERROR", "TIMEOUT"}:
            return "mechanical"

    if _rule_category_expected(bot_folder, status, message):
        return "expected"

    for needle in _EXPECTED_MESSAGE_NEEDLES:
        if needle in msg_low:
            return "expected"

    if status in _MECHANICAL_STATUSES:
        return "mechanical"

    for needle in _MECHANICAL_MESSAGE_NEEDLES:
        if needle in msg_low:
            return "mechanical"

    if status == "skipped":
        return "expected"

    if status in {"declined", "failure", "failed"} and any(
        x in msg_low for x in ("declined", "not found", "no policy", "issuer")
    ):
        return "expected"

    if status in {"error", "failed", "failure"}:
        return "mechanical"

    if not status and not message:
        return "success"

    if status:
        return "mechanical"
    return "success"


def _path_excluded(path: Path) -> bool:
    low = str(path).lower().replace("\\", "/")
    return any(part in low for part in _ARTIFACT_EXCLUDE_PARTS)


def _path_in_skip_results_zone(path: Path) -> bool:
    low = str(path).lower().replace("\\", "/")
    return (
        "/results/work log/" in low
        or "/results/fleet/" in low
        or "/results/system/" in low
    )


def _is_complete_artifact(path: Path) -> bool:
    if path.suffix.lower() != ".csv":
        return False
    if "complete" not in path.name.lower():
        return False
    if _path_excluded(path) or _path_in_skip_results_zone(path):
        return False
    return True


def _is_worker_artifact(path: Path) -> bool:
    name = path.name.lower()
    if _path_excluded(path) or _path_in_skip_results_zone(path):
        return False
    return name.startswith("worker_") and name.endswith("_results.csv")


def _directory_has_complete(parent: Path) -> bool:
    try:
        for child in parent.iterdir():
            if child.is_file() and _is_complete_artifact(child):
                return True
    except OSError:
        return False
    return False


def _resolve_bot_folder(
    path: Path,
    folders: set[str],
    results_map: dict[str, str],
) -> str | None:
    return _bot_folder_from_path(path, folders) or _bot_folder_from_results_path(
        path, results_map
    )


def _apply_artifact_post_filters(by_bot: dict[str, list[Path]]) -> dict[str, list[Path]]:
    for folder, paths in list(by_bot.items()):
        by_dir: dict[str, list[Path]] = {}
        for p in paths:
            by_dir.setdefault(str(p.parent.resolve()).lower(), []).append(p)
        kept: list[Path] = []
        for group in by_dir.values():
            complete = [p for p in group if "complete" in p.name.lower()]
            kept.extend(complete if complete else group)
        by_bot[folder] = kept

    for folder, paths in list(by_bot.items()):
        if folder != _AUTH_CRON_FOLDER:
            continue
        finals = [p for p in paths if "complete_auth" in p.name.lower()]
        if finals:
            by_bot[folder] = finals
    return by_bot


def _bot_folder_from_path(path: Path, folder_names: set[str]) -> str | None:
    parts = [p for p in path.parts]
    for idx, part in enumerate(parts):
        if part == "bots" and idx + 1 < len(parts):
            candidate = parts[idx + 1]
            if candidate in folder_names:
                return candidate
    return None


def _bot_folder_from_results_path(path: Path, results_map: dict[str, str]) -> str | None:
    parts = path.parts
    for idx, part in enumerate(parts):
        if part.casefold() != "results" or idx + 1 >= len(parts):
            continue
        bot_part = parts[idx + 1]
        if bot_part.casefold() in _RESULTS_SKIP_DIRS:
            return None
        return results_map.get(bot_part.casefold())
    return None


def discover_run_artifacts(
    since: datetime,
    *,
    bot_folders: set[str] | None = None,
    entries: list[Any] | None = None,
) -> dict[str, list[Path]]:
    """Map bot folder → CSV paths (COMPLETE + worker results) modified on/after since."""
    folders = bot_folders or set()
    by_bot: dict[str, list[Path]] = {f: [] for f in folders}
    seen_path: set[str] = set()
    seen_artifact: set[str] = set()
    results_map = _results_name_to_folder(entries or [])

    def _maybe_add(path: Path, folder: str | None) -> None:
        if not folder or folder not in folders:
            return
        try:
            key = str(path.resolve()).lower()
        except OSError:
            return
        if key in seen_path:
            return
        dedupe = _artifact_dedupe_key(folder, path)
        if dedupe in seen_artifact:
            return
        seen_path.add(key)
        seen_artifact.add(dedupe)
        by_bot.setdefault(folder, []).append(path)

    for root in artifact_search_roots():
        for path in root.rglob("*.csv"):
            if not path.is_file():
                continue
            if not (_is_complete_artifact(path) or _is_worker_artifact(path)):
                continue
            if _is_worker_artifact(path) and not _is_complete_artifact(path):
                if _directory_has_complete(path.parent):
                    continue
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime)
            except OSError:
                continue
            if mtime < since:
                continue
            folder = _resolve_bot_folder(path, folders, results_map)
            _maybe_add(path, folder)

    return _apply_artifact_post_filters(by_bot)


@dataclass
class CoverageAudit:
    window_days: int
    search_roots: list[Path]
    data_roots: list[Path]
    complete_files_seen: int
    universe_complete_keys: int
    indexed_dedupe_keys: int
    missing_complete_keys: int
    unmapped_complete: list[Path]
    per_bot_indexed: dict[str, int]
    usb_root_present: bool


def run_coverage_audit(*, days: int = 90) -> CoverageAudit:
    """Compare visible COMPLETE CSVs vs what discover_run_artifacts indexes."""
    until = date.today()
    since = until - timedelta(days=max(1, days))
    since_dt = datetime.combine(since, datetime.min.time())

    entries = load_registry()
    folders = {e.folder for e in entries}
    results_map = _results_name_to_folder(entries)
    indexed = discover_run_artifacts(since_dt, bot_folders=folders, entries=entries)
    indexed_keys: set[str] = set()
    per_bot: dict[str, int] = {}
    for folder, paths in indexed.items():
        complete_paths = [p for p in paths if _is_complete_artifact(p)]
        per_bot[folder] = len(complete_paths)
        for path in complete_paths:
            indexed_keys.add(_artifact_dedupe_key(folder, path))

    universe_keys: set[str] = set()
    unmapped: list[Path] = []
    complete_seen = 0
    search_roots = artifact_search_roots()
    data_roots = fleet_data_roots()

    for root in search_roots:
        for path in root.rglob("*.csv"):
            if not path.is_file() or not _is_complete_artifact(path):
                continue
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime)
            except OSError:
                continue
            if mtime < since_dt:
                continue
            complete_seen += 1
            folder = _resolve_bot_folder(path, folders, results_map)
            if not folder:
                unmapped.append(path)
                continue
            universe_keys.add(_artifact_dedupe_key(folder, path))

    missing = universe_keys - indexed_keys
    usb_present = any(
        str(r.resolve()).lower().startswith("e:\\") or str(r).lower().startswith("e:/")
        for r in data_roots
        if r.exists()
    )

    return CoverageAudit(
        window_days=days,
        search_roots=search_roots,
        data_roots=data_roots,
        complete_files_seen=complete_seen,
        universe_complete_keys=len(universe_keys),
        indexed_dedupe_keys=len(indexed_keys),
        missing_complete_keys=len(missing),
        unmapped_complete=unmapped,
        per_bot_indexed=per_bot,
        usb_root_present=usb_present,
    )


def format_coverage_audit_report(audit: CoverageAudit) -> str:
    lines = [
        f"Fleet COMPLETE coverage audit ({audit.window_days} days)",
        f"Data roots ({len(audit.data_roots)}):",
    ]
    for root in audit.data_roots:
        lines.append(f"  - {root}")
    lines.append(f"Search roots ({len(audit.search_roots)}):")
    for root in audit.search_roots:
        lines.append(f"  - {root}")
    lines.append(f"USB publish root visible: {'yes' if audit.usb_root_present else 'no'}")
    lines.append(
        f"COMPLETE files seen: {audit.complete_files_seen} · "
        f"mapped universe keys: {audit.universe_complete_keys} · "
        f"indexed keys: {audit.indexed_dedupe_keys} · "
        f"missing from index: {audit.missing_complete_keys}"
    )
    lines.append(f"Unmapped COMPLETE files: {len(audit.unmapped_complete)}")
    for path in audit.unmapped_complete[:20]:
        lines.append(f"  - {path}")
    if len(audit.unmapped_complete) > 20:
        lines.append(f"  ... and {len(audit.unmapped_complete) - 20} more")
    return "\n".join(lines) + "\n"


def _parse_csv_rows(path: Path) -> list[dict[str, str]]:
    try:
        with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
            return list(csv.DictReader(handle))
    except OSError:
        return []


def load_patch_fix_counts(since: date) -> dict[str, int]:
    path = hub_root() / "command_center" / "patch_notes.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    counts: Counter[str] = Counter()
    for release in data.get("releases") or []:
        rel_date = str(release.get("date") or "")[:10]
        try:
            when = datetime.strptime(rel_date, "%Y-%m-%d").date()
        except ValueError:
            continue
        if when < since:
            continue
        for item in release.get("items") or []:
            if str(item.get("target") or "") != "bot":
                continue
            bot_id = str(item.get("bot_id") or "").strip()
            if bot_id:
                counts[bot_id] += 1
    return dict(counts)


def _letter_grade(reliability_pct: float, total_rows: int) -> str:
    if total_rows < 50:
        return "Insufficient data"
    if reliability_pct >= 95:
        return "A"
    if reliability_pct >= 85:
        return "B"
    if reliability_pct >= 70:
        return "C"
    return "D"


def aggregate_bot_stats(
    entry: Any,
    *,
    since: date,
    until: date,
    artifacts: list[Path],
    fix_churn: int,
) -> BotHealthStats:
    manifest = entry.manifest or {}
    name = str(manifest.get("name") or entry.folder)
    version = str(manifest.get("version") or "—")
    description = plain_description_for(
        entry.id, str(manifest.get("description") or "")
    )

    run_packets = load_runs_in_range_fleet(name, since, until)
    run_count = len(run_packets)

    success = expected = mechanical = 0
    mech_counter: Counter[str] = Counter()

    for path in artifacts:
        for row in _parse_csv_rows(path):
            bucket = classify_row(row, entry.folder)
            if bucket == "success":
                success += 1
            elif bucket == "expected":
                expected += 1
            else:
                mechanical += 1
                mech_counter[_normalize_issue_key(row, entry.folder)] += 1

    total = success + expected + mechanical
    reliability = round(100.0 * (1.0 - mechanical / max(total, 1)), 1)
    intent = round(100.0 * (success + expected) / max(total, 1), 1)

    stats = BotHealthStats(
        bot_id=entry.id,
        folder=entry.folder,
        name=name,
        version=version,
        description=description,
        run_count=run_count,
        artifact_count=len(artifacts),
        total_rows=total,
        success_rows=success,
        expected_rows=expected,
        mechanical_rows=mechanical,
        fix_churn=fix_churn,
        top_mechanical=mech_counter.most_common(3),
        reliability_pct=reliability,
        intent_pct=intent,
    )
    stats.letter_grade = _letter_grade(reliability, total)
    return stats


def build_fleet_report(*, days: int = 90) -> FleetHealthReport:
    until = date.today()
    since = until - timedelta(days=max(1, days))
    since_dt = datetime.combine(since, datetime.min.time())

    entries = load_registry()
    folders = {e.folder for e in entries}
    artifacts_by_folder = discover_run_artifacts(
        since_dt, bot_folders=folders, entries=entries
    )
    fix_counts = load_patch_fix_counts(since)

    bots: list[BotHealthStats] = []
    for entry in entries:
        bots.append(
            aggregate_bot_stats(
                entry,
                since=since,
                until=until,
                artifacts=artifacts_by_folder.get(entry.folder, []),
                fix_churn=int(fix_counts.get(entry.id, 0)),
            )
        )
    bots.sort(key=lambda b: (-b.reliability_pct if b.has_enough_data else -1, b.name.lower()))

    return FleetHealthReport(
        generated_at=datetime.now(),
        window_days=days,
        since_date=since,
        until_date=until,
        bots=bots,
        hub_root=hub_root(),
    )


def _grade_color(grade: str) -> str:
    return {
        "A": "#15803d",
        "B": "#2563eb",
        "C": "#ca8a04",
        "D": "#b91c1c",
    }.get(grade, "#64748b")


def build_fleet_html(report: FleetHealthReport) -> str:
    when = report.generated_at
    month_label = when.strftime("%b %Y")
    summary_cards = f"""
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:18px;">
        <tr>
          <td style="padding:12px 14px;border:1px solid {_EMAIL_CARD_BORDER};border-radius:8px;background:#f8fafc;width:33%;">
            <div style="font-size:10px;text-transform:uppercase;color:{_EMAIL_HEADER_MUTED};">Avg reliability</div>
            <div style="font-size:1.35rem;font-weight:700;color:{_EMAIL_HEADER_INK};">{report.avg_reliability:.1f}%</div>
          </td>
          <td style="width:8px;"></td>
          <td style="padding:12px 14px;border:1px solid {_EMAIL_CARD_BORDER};border-radius:8px;background:#f8fafc;width:33%;">
            <div style="font-size:10px;text-transform:uppercase;color:{_EMAIL_HEADER_MUTED};">Rows analyzed</div>
            <div style="font-size:1.35rem;font-weight:700;color:{_EMAIL_HEADER_INK};">{report.total_rows:,}</div>
          </td>
          <td style="width:8px;"></td>
          <td style="padding:12px 14px;border:1px solid {_EMAIL_CARD_BORDER};border-radius:8px;background:#f8fafc;width:33%;">
            <div style="font-size:10px;text-transform:uppercase;color:{_EMAIL_HEADER_MUTED};">Low confidence bots</div>
            <div style="font-size:1.35rem;font-weight:700;color:{_EMAIL_HEADER_INK};">{report.insufficient_count}</div>
          </td>
        </tr>
      </table>"""

    rows_html: list[str] = []
    for bot in sorted(report.bots, key=lambda b: b.name.lower()):
        grade = bot.letter_grade
        color = _grade_color(grade if len(grade) == 1 else "")
        rows_html.append(
            f"<tr>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;\">{escape(bot.name)}</td>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;\">{escape(bot.version)}</td>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;font-weight:700;color:{color};\">"
            f"{bot.reliability_pct:.1f}% ({escape(grade)})</td>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;\">{bot.intent_pct:.1f}%</td>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;\">{bot.run_count}</td>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;\">{bot.total_rows:,}</td>"
            f"<td style=\"padding:8px 10px;border-bottom:1px solid #e2e8f0;\">{bot.fix_churn}</td>"
            f"</tr>"
        )

    desc_blocks: list[str] = []
    for bot in sorted(report.bots, key=lambda b: b.name.lower()):
        desc_blocks.append(
            f"<div style=\"margin:0 0 14px 0;padding:0 0 14px 0;border-bottom:1px solid #e2e8f0;\">"
            f"<div style=\"font-weight:700;color:{_EMAIL_HEADER_INK};font-size:13px;\">{escape(bot.name)}</div>"
            f"<div style=\"margin-top:6px;font-size:13px;line-height:1.55;color:#334155;\">{escape(bot.description)}</div>"
            f"</div>"
        )
    descriptions_html = (
        f"<div style=\"margin-top:24px;font-size:11px;font-weight:700;"
        f"letter-spacing:0.06em;text-transform:uppercase;color:#64748b;\">What each bot does</div>"
        f"<div style=\"margin-top:12px;\">{''.join(desc_blocks)}</div>"
    )

    attention = [
        b
        for b in report.bots
        if b.has_enough_data and b.mechanical_rows > 0
    ]
    attention.sort(key=lambda b: b.reliability_pct)
    attention = attention[:3]
    attention_html = ""
    if attention:
        blocks: list[str] = []
        for bot in attention:
            issues = ", ".join(f"{msg} ({n})" for msg, n in bot.top_mechanical) or "—"
            blocks.append(
                f"<li><strong>{escape(bot.name)}</strong> — {bot.reliability_pct:.1f}% reliability; "
                f"{escape(issues)}</li>"
            )
        attention_html = (
            f"<div style=\"margin-top:22px;font-size:11px;font-weight:700;"
            f"letter-spacing:0.06em;text-transform:uppercase;color:#64748b;\">Needs attention</div>"
            f"<ul style=\"margin:8px 0 0 18px;padding:0;color:#334155;font-size:13px;line-height:1.5;\">"
            + "".join(blocks)
            + "</ul>"
        )

    footer = (
        "Scores reflect observed runs across local hub, shared publish folder (Ops Lead/Operator C), and USB copy "
        "when present — Work Log + COMPLETE CSVs under bots/source/runs and Results mirrors. "
        "Duplicate mirrored COMPLETE files (same name + size) are counted once. "
        "Issuer declines, duplicates, and policy/recording business outcomes are not counted as mechanical failures."
    )

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"></head>
<body style="margin:0;padding:24px;background:transparent;font-family:{_CC_FONT};">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="max-width:960px;margin:0 auto;background:#ffffff;border-radius:10px;
                border:1px solid {_EMAIL_CARD_BORDER};overflow:hidden;
                box-shadow:0 8px 24px rgba(15,23,42,0.12);">
    <tr><td style="background:{_EMAIL_HEADER_BG};padding:20px 24px;border-bottom:1px solid {_EMAIL_CARD_BORDER};">
      <div style="font-size:1.15rem;font-weight:700;color:{_EMAIL_HEADER_INK};">
        Command Center Fleet Health — {report.window_days}-day reliability ({escape(month_label)})
      </div>
      <div style="font-size:0.78rem;color:{_EMAIL_HEADER_MUTED};margin-top:6px;">
        Window {report.since_date.isoformat()} → {report.until_date.isoformat()} · Generated {escape(when.strftime("%Y-%m-%d %I:%M %p"))}
      </div>
    </td></tr>
    <tr><td style="padding:20px 24px 24px;background:#ffffff;">
      {summary_cards}
      <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:13px;">
        <thead>
          <tr style="background:#f1f5f9;text-align:left;">
            <th style="padding:8px 10px;">Bot</th>
            <th style="padding:8px 10px;">Ver</th>
            <th style="padding:8px 10px;">Reliability</th>
            <th style="padding:8px 10px;">Intent</th>
            <th style="padding:8px 10px;">Runs</th>
            <th style="padding:8px 10px;">Rows</th>
            <th style="padding:8px 10px;">Fixes</th>
          </tr>
        </thead>
        <tbody>
          {"".join(rows_html)}
        </tbody>
      </table>
      {descriptions_html}
      {attention_html}
      <p style="margin-top:20px;font-size:11px;color:#64748b;line-height:1.45;">{escape(footer)}</p>
    </td></tr>
  </table>
</body></html>"""


def build_fleet_plain(report: FleetHealthReport) -> str:
    lines = [
        f"Command Center Fleet Health — {report.window_days} days",
        f"Window: {report.since_date} → {report.until_date}",
        f"Avg reliability (bots with ≥50 rows): {report.avg_reliability:.1f}%",
        f"Total rows: {report.total_rows:,}",
        "",
        f"{'Bot':<32} {'Rel%':>6} {'Grade':>12} {'Intent%':>8} {'Runs':>5} {'Rows':>8} {'Fixes':>5}",
        "-" * 88,
    ]
    for bot in sorted(report.bots, key=lambda b: b.name.lower()):
        lines.append(
            f"{bot.name[:32]:<32} {bot.reliability_pct:>6.1f} {bot.letter_grade:>12} "
            f"{bot.intent_pct:>8.1f} {bot.run_count:>5} {bot.total_rows:>8,} {bot.fix_churn:>5}"
        )
    lines.extend(
        [
            "",
            "Needs attention (lowest reliability with ≥50 rows):",
        ]
    )
    attention = sorted(
        [b for b in report.bots if b.has_enough_data],
        key=lambda b: b.reliability_pct,
    )[:3]
    if not attention:
        lines.append("  (none with sufficient row volume)")
    else:
        for bot in attention:
            issues = ", ".join(f"{m}({n})" for m, n in bot.top_mechanical) or "—"
            lines.append(f"  - {bot.name}: {bot.reliability_pct:.1f}% — {issues}")
    lines.extend(["", "What each bot does:", ""])
    for bot in sorted(report.bots, key=lambda b: b.name.lower()):
        lines.append(f"{bot.name}")
        lines.append(f"  {bot.description}")
        lines.append("")
    lines.append(
        "Note: scores merge local + shared fleet folders; business declines/skips are not mechanical failures."
    )
    return "\n".join(lines) + "\n"


def write_fleet_artifacts(report: FleetHealthReport, dest_dir: Path | None = None) -> tuple[Path, Path]:
    root = dest_dir or (hub_root() / "Results" / "Fleet")
    root.mkdir(parents=True, exist_ok=True)
    stamp = report.generated_at.strftime("%Y%m%d")
    html_path = root / f"bot_health_report_{stamp}.html"
    csv_path = root / f"fleet_bot_health_summary_{stamp}.csv"

    html_path.write_text(build_fleet_html(report), encoding="utf-8")

    fieldnames = [
        "bot_id",
        "name",
        "version",
        "reliability_pct",
        "intent_pct",
        "letter_grade",
        "run_count",
        "artifact_count",
        "total_rows",
        "success_rows",
        "expected_rows",
        "mechanical_rows",
        "fix_churn",
        "top_mechanical",
        "description",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for bot in report.bots:
            writer.writerow(
                {
                    "bot_id": bot.bot_id,
                    "name": bot.name,
                    "version": bot.version,
                    "reliability_pct": bot.reliability_pct,
                    "intent_pct": bot.intent_pct,
                    "letter_grade": bot.letter_grade,
                    "run_count": bot.run_count,
                    "artifact_count": bot.artifact_count,
                    "total_rows": bot.total_rows,
                    "success_rows": bot.success_rows,
                    "expected_rows": bot.expected_rows,
                    "mechanical_rows": bot.mechanical_rows,
                    "fix_churn": bot.fix_churn,
                    "top_mechanical": "; ".join(f"{m} ({n})" for m, n in bot.top_mechanical),
                    "description": bot.description,
                }
            )
    return html_path, csv_path


def fleet_email_subject(report: FleetHealthReport) -> str:
    month = report.generated_at.strftime("%b %Y")
    return f"Command Center Fleet Health — {report.window_days}-day reliability ({month})"
