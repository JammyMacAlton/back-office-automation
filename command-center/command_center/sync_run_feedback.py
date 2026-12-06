"""
Sync bot run summaries to Obsidian Run Log.md (QoL-N8 feedback loop).

Automatic: called from mirror_run after payment-bot runs.
Manual:
  python command_center/sync_run_feedback.py --bot "PrivateCompany2 Collection Cron" --run 20260818_101640
  python command_center/sync_run_feedback.py  # PrivateCompany3 legacy — latest PrivateCompany3 run
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:
    from command_center.paths import hub_root  # type: ignore[no-redef]

_LOG = logging.getLogger(__name__)

PAYMENT_BOTS_WITH_FEEDBACK = frozenset(
    {"PrivateCompany2 Collection Cron", "Auth Cron", "PrivateCompany2 Loan Mod"}
)

PRIVATECOMPANY3_RUNS = hub_root() / "bots" / "PrivateCompany3 Policy Conversion" / "source" / "runs"
PRIVATECOMPANY3_NOTE_RELATIVE = (
    Path("Projects") / "Command Center Hub" / "08 Bot Run Feedback Loop.md"
)

SUCCESS_RE = re.compile(r"Quote (\d+) → SUCCESS", re.I)
FAILURE_RE = re.compile(r"Quote (\d+) → FAILURE · (.+)$", re.I)

HISTORY_SCAN_RE = re.compile(
    r"Loan (\d+) — Payment History scan:", re.I
)
PROCESSING_RE = re.compile(r"Processing loan (\d+)", re.I)
SKIP_RE = re.compile(
    r"Loan (\d+) skipped", re.I
)


def obsidian_vault_root() -> Path:
    env = os.environ.get("OBSIDIAN_VAULT", "").strip()
    if env:
        return Path(env)
    candidates = [
        Path(
            "C:/Users/<user>/OneDrive - PrivateCompany"
            "/Desktop/ObsidianVault/New Vault"
        ),
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def run_log_note_path(bot_folder: str) -> Path:
    return obsidian_vault_root() / "Projects" / bot_folder / "Run Log.md"


def privatecompany3_obsidian_note() -> Path:
    return obsidian_vault_root() / PRIVATECOMPANY3_NOTE_RELATIVE


def _results_root() -> Path:
    return hub_root() / "Results"


def resolve_results_run(bot_folder: str, run_id: str | None = None) -> Path | None:
    bot_dir = _results_root() / bot_folder
    if not bot_dir.is_dir():
        return None
    if run_id:
        run_dir = bot_dir / run_id
        return run_dir if run_dir.is_dir() else None
    dirs = sorted(
        (d for d in bot_dir.iterdir() if d.is_dir()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    return dirs[0] if dirs else None


def detect_charge_after_history_scan(log_paths: list[Path]) -> list[str]:
    """Flag loans scanned on Payment History then charged without a skip line."""
    pending: dict[str, bool] = {}
    anomalies: list[str] = []
    seen: set[str] = set()

    for log_path in sorted(log_paths):
        try:
            text = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            skip_match = SKIP_RE.search(line)
            if skip_match:
                pending.pop(skip_match.group(1), None)
                continue
            scan_match = HISTORY_SCAN_RE.search(line)
            if scan_match:
                pending[scan_match.group(1)] = True
                continue
            proc_match = PROCESSING_RE.search(line)
            if proc_match:
                loan_id = proc_match.group(1)
                if pending.get(loan_id) and loan_id not in seen:
                    seen.add(loan_id)
                    anomalies.append(loan_id)
                pending.pop(loan_id, None)
    return anomalies


def _read_run_summary(run_dir: Path) -> dict[str, Any]:
    summary_path = run_dir / "run_summary.json"
    if not summary_path.is_file():
        return {}
    try:
        return json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _complete_csv(run_dir: Path) -> Path | None:
    matches = sorted(run_dir.glob("*_COMPLETE*.csv"))
    return matches[0] if matches else None


def _bot_version_from_manifest(bot_folder: str) -> str:
    manifest = hub_root() / "bots" / bot_folder / "bot_manifest.json"
    if not manifest.is_file():
        return ""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(data.get("version") or "")


def summarize_results_run(run_dir: Path, bot_folder: str) -> dict[str, Any]:
    summary = _read_run_summary(run_dir)
    run_id = run_dir.name
    logs = sorted(run_dir.glob("worker_*.log"))
    anomalies = detect_charge_after_history_scan(logs) if bot_folder == "PrivateCompany2 Collection Cron" else []

    status_counts = dict(summary.get("status_counts") or {})
    top_skip = list(summary.get("top_skip_reasons") or [])
    top_errors = list(summary.get("top_error_reasons") or [])
    bot_version = str(summary.get("bot_version") or "") or _bot_version_from_manifest(bot_folder)

    if not top_skip or not top_errors:
        csv_path = _complete_csv(run_dir)
        if csv_path and csv_path.is_file():
            try:
                from run_errors import summarize_outcome_messages
            except ImportError:
                from command_center.run_errors import summarize_outcome_messages  # type: ignore
            grouped = summarize_outcome_messages(csv_path, bot_folder)
            top_skip = top_skip or grouped.get("top_skip_reasons") or []
            top_errors = top_errors or grouped.get("top_error_reasons") or []

    return {
        "run_id": run_id,
        "bot_folder": bot_folder,
        "bot_version": bot_version,
        "machine": str(summary.get("machine") or ""),
        "user": str(summary.get("user") or ""),
        "finished_at": str(summary.get("finished_at") or ""),
        "status_counts": status_counts,
        "top_skip_reasons": top_skip,
        "top_error_reasons": top_errors,
        "anomalies": anomalies,
        "results_path": str(run_dir),
        "workers": len(logs),
    }


def _format_reason_line(items: list[dict[str, Any]]) -> str:
    if not items:
        return "none"
    parts = []
    for item in items[:5]:
        reason = str(item.get("reason") or "unknown")
        count = int(item.get("count") or 0)
        parts.append(f"{reason} ({count})")
    return ", ".join(parts)


def format_run_log_block(summary: dict[str, Any]) -> str:
    run_id = summary.get("run_id") or "unknown"
    version = summary.get("bot_version") or "?"
    machine = summary.get("machine") or "?"
    bot_folder = summary.get("bot_folder") or "Bot"
    lines = [
        f"## {run_id} · {bot_folder} v{version} · {machine}",
        "",
        "| Status | Count |",
        "|--------|------:|",
    ]
    for status, count in sorted((summary.get("status_counts") or {}).items()):
        lines.append(f"| {status} | {count} |")
    lines.extend(
        [
            "",
            f"**Top skip reasons:** {_format_reason_line(summary.get('top_skip_reasons') or [])}",
            f"**Top errors:** {_format_reason_line(summary.get('top_error_reasons') or [])}",
        ]
    )
    anomalies = summary.get("anomalies") or []
    if anomalies:
        shown = anomalies[:12]
        anomaly_text = ", ".join(
            f"loan {loan_id} — charged after history scan without skip"
            for loan_id in shown
        )
        extra = len(anomalies) - len(shown)
        if extra > 0:
            anomaly_text += f" (+{extra} more)"
        lines.append(f"**Anomalies:** {anomaly_text}")
    lines.append(f"**Path:** `{summary.get('results_path') or ''}`")
    lines.append("")
    return "\n".join(lines)


def append_bot_run_log(note_path: Path, summary: dict[str, Any]) -> None:
    run_id = str(summary.get("run_id") or "")
    block = format_run_log_block(summary)
    marker = "## Run log"
    if note_path.is_file():
        text = note_path.read_text(encoding="utf-8")
    else:
        text = (
            f"# {summary.get('bot_folder', 'Bot')} — Run Log\n\n"
            f"Auto-appended after each hub run (Command Center feedback loop).\n\n"
            f"{marker}\n\n"
        )
    if run_id and run_id in text:
        _LOG.info("Run %s already in %s — skipping duplicate", run_id, note_path)
        return
    idx = text.find(marker)
    if idx == -1:
        text = text.rstrip() + f"\n\n{marker}\n\n"
        idx = text.find(marker)
    insert_at = idx + len(marker)
    while insert_at < len(text) and text[insert_at] in "\r\n":
        insert_at += 1
    if insert_at < len(text) and not text[insert_at:insert_at + 1].isspace():
        insert_at += 1
    text = text[:insert_at] + "\n\n" + block + text[insert_at:]
    text = re.sub(
        r"^updated: .+$",
        f"updated: {datetime.now().strftime('%Y-%m-%d')}",
        text,
        count=1,
        flags=re.M,
    )
    note_path.parent.mkdir(parents=True, exist_ok=True)
    note_path.write_text(text, encoding="utf-8")
    _LOG.info("Appended run log for %s → %s", run_id, note_path)


def append_from_mirror(run_dir: Path, bot_folder: str) -> None:
    if bot_folder not in PAYMENT_BOTS_WITH_FEEDBACK:
        return
    summary = summarize_results_run(run_dir, bot_folder)
    note_path = run_log_note_path(bot_folder)
    append_bot_run_log(note_path, summary)


def latest_privatecompany3_run_dir(explicit: str | None) -> Path | None:
    if explicit:
        p = PRIVATECOMPANY3_RUNS / explicit
        return p if p.is_dir() else None
    if not PRIVATECOMPANY3_RUNS.is_dir():
        return None
    dirs = sorted(
        (d for d in PRIVATECOMPANY3_RUNS.iterdir() if d.is_dir()),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    return dirs[0] if dirs else None


def summarize_privatecompany3_run(run_dir: Path) -> dict[str, Any]:
    successes: list[str] = []
    failures: list[tuple[str, str]] = []
    for log in sorted(run_dir.glob("worker_*.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        for match in SUCCESS_RE.finditer(text):
            quote = match.group(1)
            if quote not in successes:
                successes.append(quote)
        for match in FAILURE_RE.finditer(text):
            quote, msg = match.group(1), match.group(2).strip()
            if not any(item[0] == quote for item in failures):
                failures.append((quote, msg[:120]))
    workers = len(list(run_dir.glob("worker_*.log")))
    return {
        "run_id": run_dir.name,
        "workers": workers,
        "success_count": len(successes),
        "failure_count": len(failures),
        "successes": successes,
        "failures": failures,
    }


def append_privatecompany3_run_log_row(note_path: Path, summary: dict[str, Any]) -> None:
    if not note_path.is_file():
        raise FileNotFoundError(note_path)
    text = note_path.read_text(encoding="utf-8")
    fail_note = ", ".join(q for q, _ in summary["failures"][:8]) or "none"
    if summary["failures"]:
        fail_note += f" ({summary['failures'][0][1][:60]}…)"
    row = (
        f"| {summary['run_id']} | {summary['workers']} | "
        f"{summary['success_count']} OK | {fail_note} | "
        f"`…/runs/{summary['run_id']}/` |"
    )
    marker = "## Run log index"
    if marker not in text:
        text += f"\n\n{marker}\n\n| Run ID | Workers | Outcome | Notes | Log path |\n"
        text += "|--------|---------|---------|-------|----------|\n"
    elif "| Run ID | Workers |" not in text:
        text += "\n| Run ID | Workers | Outcome | Notes | Log path |\n"
        text += "|--------|---------|---------|-------|----------|\n"
    if summary["run_id"] in text:
        print(f"Run {summary['run_id']} already in note — skipping duplicate row")
        return
    idx = text.find(marker)
    header_end = text.find("\n\n", text.find("|--------|---------", idx))
    if header_end == -1:
        header_end = text.find("\n", text.find("|--------|---------", idx))
    insert_at = header_end + 1 if header_end != -1 else len(text)
    text = text[:insert_at] + row + "\n" + text[insert_at:]
    text = re.sub(
        r"^updated: .+$",
        f"updated: {datetime.now().strftime('%Y-%m-%d')}",
        text,
        count=1,
        flags=re.M,
    )
    note_path.write_text(text, encoding="utf-8")
    print(f"Appended PrivateCompany3 run log row for {summary['run_id']} -> {note_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync bot run summary to Obsidian")
    parser.add_argument("--bot", help="Bot folder name e.g. 'PrivateCompany2 Collection Cron'")
    parser.add_argument("--run", help="Results run folder stamp e.g. 20260818_101640")
    parser.add_argument("--note", type=Path, default=None)
    args = parser.parse_args()

    if args.bot:
        run_dir = resolve_results_run(args.bot, args.run)
        if not run_dir:
            raise SystemExit(f"No Results run found for bot {args.bot!r}")
        summary = summarize_results_run(run_dir, args.bot)
        note_path = run_log_note_path(args.bot)
        append_bot_run_log(note_path, summary)
        print(f"Appended run log for {summary['run_id']} -> {note_path}")
        if summary.get("anomalies"):
            print("Anomalies:", ", ".join(summary["anomalies"]))
        return

    run_dir = latest_privatecompany3_run_dir(args.run)
    if not run_dir:
        raise SystemExit(f"No PrivateCompany3 run directory found under {PRIVATECOMPANY3_RUNS}")
    summary = summarize_privatecompany3_run(run_dir)
    print(
        f"PrivateCompany3 run {summary['run_id']}: {summary['success_count']} success, "
        f"{summary['failure_count']} failure ({summary['workers']} workers)"
    )
    for quote, msg in summary["failures"]:
        print(f"  FAIL {quote}: {msg}")
    append_privatecompany3_run_log_row(args.note or privatecompany3_obsidian_note(), summary)


if __name__ == "__main__":
    main()
