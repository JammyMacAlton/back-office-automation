"""Auth Cron run report — summary by reason_code + optional per-reason CSV exports."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import sys
from collections import Counter
from pathlib import Path

_HUB = Path(__file__).resolve().parents[1]
if str(_HUB) not in sys.path:
    sys.path.insert(0, str(_HUB))

_AUTH_CORE_PATH = _HUB / "bots" / "Auth Cron" / "source" / "auth_core.py"
_spec = importlib.util.spec_from_file_location("auth_core_report", _AUTH_CORE_PATH)
auth_core = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(auth_core)

INPUT_COLUMNS = ("quote_id", "policy_no", "amount", "Quote ID", "Policy No", "Amount")
RETRY_CODES = frozenset({"CARD_EXPIRED", "CARD_INVALID"})


def _normalize_row(row: dict[str, str]) -> dict[str, str]:
    out = dict(row)
    status = (out.get("status") or "").strip()
    message = (out.get("message") or "").strip()
    code = (out.get("reason_code") or "").strip()
    detail = (out.get("reason_detail") or "").strip()
    if not code:
        status, code, detail = auth_core.parse_auth_reason(message)
        out["status"] = status
        out["reason_code"] = code
        out["reason_detail"] = detail
    elif not detail:
        _, _, detail = auth_core.parse_auth_reason(message or code)
        out["reason_detail"] = detail
    if not status:
        out["status"] = auth_core.parse_auth_reason(message)[0]
    return out


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def _merge_run_workers(run_dir: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for worker_csv in sorted(run_dir.glob("worker_*_results.csv")):
        rows.extend(_read_csv(worker_csv))
    return rows


def _resolve_run_dir(bot_name: str, run_id: str) -> Path:
    candidates = [
        _HUB / "bots" / bot_name / "source" / "runs" / run_id,
        _HUB / "dist" / "Command Center" / "bots" / bot_name / "source" / "runs" / run_id,
        _HUB / "_internal" / "dev" / "dist" / "Command Center" / "bots" / bot_name / "source" / "runs" / run_id,
        Path(r"E:\New UI for Bot Test") / "dist" / "Command Center" / "bots" / bot_name / "source" / "runs" / run_id,
        Path(r"E:\New UI for Bot Test") / "_internal" / "dev" / "dist" / "Command Center" / "bots" / bot_name / "source" / "runs" / run_id,
    ]
    for path in candidates:
        if path.is_dir():
            return path
    raise FileNotFoundError(f"Run folder not found for {bot_name}/{run_id}")


def _stem_from_input(input_path: Path) -> str:
    name = input_path.name
    for suffix in ("_COMPLETE_AUTH.csv", "_COMPLETE.csv", ".csv"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return input_path.stem


def _write_csv(path: Path, rows: list[dict[str, str]], fieldnames: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    if fieldnames is None:
        fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def build_report(rows: list[dict[str, str]], output_dir: Path, stem: str) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    normalized = [_normalize_row(row) for row in rows]
    stats = auth_core.summarize_results(normalized)
    by_reason: Counter[str] = Counter(stats.get("by_reason_code") or {})
    detail_variants: Counter[str] = Counter(
        (row.get("reason_detail") or "").strip() for row in normalized if row.get("reason_detail")
    )

    summary_path = output_dir / f"{stem}_AUTH_SUMMARY.txt"
    lines = [
        f"Auth Cron run summary — {stem}",
        f"Total rows: {stats.get('total', 0)}",
        "",
        "By status:",
    ]
    for key in ("processed", "declined", "skipped", "duplicate", "auth_error", "error"):
        count = stats.get(key, 0)
        if count:
            lines.append(f"  {key}: {count}")

    lines.extend(["", "By reason_code:"])
    for code, count in by_reason.most_common():
        lines.append(f"  {code}: {count}")

    lines.extend(["", "Top reason_detail variants:"])
    for detail, count in detail_variants.most_common(10):
        lines.append(f"  ({count}) {detail}")

    summary_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    by_reason_dir = output_dir / f"{stem}_AUTH_by_reason"
    by_reason_dir.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in normalized:
        code = row.get("reason_code") or "UNKNOWN"
        grouped.setdefault(code, []).append(row)

    all_fields: list[str] = []
    if normalized:
        for row in normalized:
            for key in row:
                if key not in all_fields:
                    all_fields.append(key)

    for code, group in sorted(grouped.items()):
        _write_csv(by_reason_dir / f"{code}.csv", group, all_fields)

    retry_rows: list[dict[str, str]] = []
    for row in normalized:
        if row.get("reason_code") in RETRY_CODES:
            retry_rows.append(
                {
                    "quote_id": row.get("quote_id") or row.get("Quote ID", ""),
                    "policy_no": row.get("policy_no") or row.get("Policy No", ""),
                    "amount": row.get("amount") or row.get("Amount", ""),
                    "reason_code": row.get("reason_code", ""),
                    "reason_detail": row.get("reason_detail", ""),
                }
            )

    if retry_rows:
        _write_csv(
            output_dir / f"{stem}_AUTH_retry_cards.csv",
            retry_rows,
            ["quote_id", "policy_no", "amount", "reason_code", "reason_detail"],
        )

    return summary_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Auth Cron COMPLETE CSV run report")
    parser.add_argument("--input", type=Path, help="Path to *_COMPLETE_AUTH.csv")
    parser.add_argument("--run", help="Run id folder under bots/Auth Cron/source/runs/")
    parser.add_argument("--bot", default="Auth Cron", help="Bot folder name (default: Auth Cron)")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory for summary + exports (default: beside input CSV)",
    )
    args = parser.parse_args(argv)

    if args.input:
        input_path = args.input.resolve()
        if not input_path.is_file():
            print(f"ERROR: input not found: {input_path}", file=sys.stderr)
            return 1
        rows = _read_csv(input_path)
        stem = _stem_from_input(input_path)
        output_dir = (args.output_dir or input_path.parent).resolve()
    elif args.run:
        run_dir = _resolve_run_dir(args.bot, args.run)
        rows = _merge_run_workers(run_dir)
        if not rows:
            print(f"ERROR: no worker results in {run_dir}", file=sys.stderr)
            return 1
        stem = args.run
        output_dir = (args.output_dir or run_dir).resolve()
    else:
        parser.error("Provide --input or --run")

    summary_path = build_report(rows, output_dir, stem)
    print(f"Wrote {summary_path}")
    print(f"Exports in {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
