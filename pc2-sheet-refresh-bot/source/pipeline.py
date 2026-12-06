from __future__ import annotations

import configparser
import csv
import json
import logging
import os
import shutil
import smtplib
import time
from email.message import EmailMessage
from datetime import date, datetime
from pathlib import Path

from . import browser_downloads as bd
from . import privatecompany6
from .config import BOT_ROOT, get, get_bool, get_int, load_config, as_run_options
from .excel_com import run_powershell

log = logging.getLogger("pc2_sheet_refresh")

MODES = ("full", "bob", "privatecompany3", "inception", "pc2trans", "privatecompany8", "ita", "schedule", "privatecompany4", "tagged", "links", "dealer", "sync")

# 2026-10-31 (Owner): "tagged" = Tagged Records from PrivateCompany1 TagDataLog ("Take off Autopay"), before sync/final_save so the
# charge lists (privatecompany2 Cron, Auth Cron, Auth Inhouse Cron, P Cron) recalc on the fresh tag list before the chain exports them.
# NON-FATAL: if the pull/paste fails the old Tagged Records tab is kept and the refresh carries on (never blocks the crons).
# 2026-10-31 (Owner "definitely refresh the links please ! thats important" / "do options 3 and 4 for now"):
#   "links"  = refresh the p- and Hold+Mod List links to Manager's OneDrive files (probe in our own Excel first, hard timeouts).
#   "dealer" = privatecompany2 Cron drops loans whose BOB Dealer is not Store 2/3 (the chain rejected them at export every day).
# Both are NON-FATAL like "tagged": any failure = WARN, old values / old formula kept, the refresh carries on.
FULL_STEPS = ("bob", "bob_tag", "privatecompany3", "privatecompany3_tag", "inception", "privatecompany4", "pc2trans", "privatecompany8", "ita", "schedule", "tagged", "links", "dealer", "sync", "final_save")

# Constant tag columns (Owner 2026-10-12): BOB "PrivateCompany2", PrivateCompany3BOB BT = "PrivateCompany3" on every data row.
# 2026-10-29 (Owner added BOB 'Autopay Tag' AV): BOB's tag column is found by its row-1 header "PrivateCompany2" (AZ today), never a fixed
# letter - 0 or 2+ "PrivateCompany2" headers = the step stops and nothing is written. "col" is only the expected letter for the log.
TAGS = {
    "bob_tag": {"sheet_regex": r"(?i)^BOB(\b|\s*-|$)", "col": "AZ", "header": "PrivateCompany2", "value": "PrivateCompany2", "label": "BOB 'PrivateCompany2' column"},
    "privatecompany3_tag": {"sheet_regex": r"(?i)^PrivateCompany3\s*BOB", "col": "BT", "value": "PrivateCompany3", "label": "PrivateCompany3BOB BT"},
}

STATUS_FILE = BOT_ROOT / "logs" / "last_run_status.json"
ITA_MARKER_DIR = BOT_ROOT / "logs"


def ita_marker(day=None) -> Path:
    """Per-day marker stamped after a successful Inception Transaction Auth step."""
    from datetime import date as _d
    return ITA_MARKER_DIR / f"ita_done_{(day or _d.today()):%Y%m%d}.txt"


def select_steps(mode: str, scheduled: bool = False, ita_first_pass_only: bool = True, day=None,
                 marker_dir: Path | None = None) -> list[str]:
    """Step list for a run. Scheduled passes skip 'ita' once today's marker exists; manual runs always include it."""
    if mode == "full":
        steps = list(FULL_STEPS)
    elif mode == "sync":
        steps = ["sync", "final_save"]
    elif mode in ("bob", "privatecompany3"):
        steps = [mode, f"{mode}_tag", "final_save"]
    else:
        steps = [mode, "final_save"]
    if scheduled and ita_first_pass_only and "ita" in steps:
        m = ita_marker(day) if marker_dir is None else Path(marker_dir) / ita_marker(day).name
        if m.exists():
            log.info("Scheduled pass: ITA already done today (%s) - skipping ita", m.name)
            steps = [s for s in steps if s != "ita"]
    return steps
GATE_HELPER = "pc2_excel_gate.ps1"
FILTER_GUARD_HELPER = "pc2_filter_guard.ps1"   # 2026-10-23: every paste script clears sheet filters (or fails closed) before pasting

DOWNLOAD_LABELS = {
    "privatecompany3": ("PrivateCompany5 PRIVATECOMPANY3 Master Account Export", "PrivateCompany3BOB"),
    "inception": ("PrivateCompany1 Master Saleslog FTP", "Inception Sales"),
    "privatecompany8": ("PrivateCompany1 Finance Pmts", "PrivateCompany8 Trans"),
    "ita": ("PrivateCompany1 Finance Pmts (yesterday..today)", "Inception Transaction Auth"),
    "tagged": ("PrivateCompany1 TagDataLog (Take off Autopay)", "Tagged Records"),
    "privatecompany4": ("PrivateCompany4 Delinquent Account Report", "PrivateCompany4 BOB"),
}

PRIVATECOMPANY6_LABELS = {
    "bob": ("PrivateCompany6 PrivateCompany2 BOB", "BOB"),
    "pc2trans": ("PrivateCompany6 PC2 Trans", "PC2 Trans"),
    "schedule": ("PrivateCompany6 PC2 Schedule", "PC2 Schedule"),
}
PRIVATECOMPANY6_PATTERNS = {
    "bob": ["query_result*PrivateCompany2*BOB*.csv", "query_result*BOB*.csv"],
    "pc2trans": ["query_result*PC2*Trans*.csv", "*PC2_Trans*.csv"],
    "schedule": ["query_result*PC2*Schedule*.csv", "*PC2_Schedule*.csv"],
}


# ------------------------------------------------------------------ errors
class ExcelCrashedError(RuntimeError):
    """Excel's COM server died during the final safety copy / Save (fatal)."""

    def __init__(self, message: str, exit_code: int, safety_copy: str | None = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.safety_copy = safety_copy


class SaveStepError(RuntimeError):
    """final_save_once.ps1 failed WITHOUT a crash (e.g. lock/upload conflict after its own 5-min retries)."""


class WorkbookInUseError(RuntimeError):
    """Preflight: someone else has the workbook open / it is read-only. The run is skipped (not retried)."""


class ExcelNotReadyError(RuntimeError):
    """READY gate / preflight timed out (Excel busy, Test PC2 not open, ...)."""


# final_save_once.ps1 exit codes
SAVE_RC_CRASH_DURING_SAVE = 70
SAVE_RC_CRASH_DURING_COPY = 71
SAVE_RC_CRASH_BEFORE_COPY = 72


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _csv_rows(path: Path) -> int | None:
    try:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
            r = csv.reader(fh)
            next(r, None)
            return sum(1 for _ in r)
    except Exception:  # noqa: BLE001
        return None


# ------------------------------------------------------------------ PowerShell helpers
def _copy_script(name: str, downloads: Path) -> Path:
    """Copy scripts/<name> (and the shared READY-gate + filter-guard helpers it dot-sources) to Downloads; return the copy."""
    for n in (GATE_HELPER, FILTER_GUARD_HELPER, name):
        src = BOT_ROOT / "scripts" / n
        if not src.is_file():
            raise FileNotFoundError(f"Missing script {src}")
        shutil.copy2(src, downloads / n)
    return downloads / name


def _ps_env(opts) -> dict:
    return {"WORKBOOK_PATH": str(opts.get("workbook") or "")}


def _export_gate_env(opts) -> None:
    """Every PowerShell step inherits these (READY gate timeout etc.)."""
    os.environ["WORKBOOK_PATH"] = str(opts.get("workbook") or "")
    os.environ["PC2_READY_TIMEOUT_SECONDS"] = str(int(opts.get("ready_gate_timeout_seconds") or 600))
    os.environ["PC2_READY_STABLE_SECONDS"] = str(int(opts.get("ready_gate_stable_seconds") or 3))


def excel_gate(opts, label: str) -> None:
    """READY gate between steps: Excel Ready, CalculationState done, Test PC2 found (waits, re-attaching)."""
    downloads = Path(opts["downloads"])
    env = dict(_ps_env(opts))
    env["PC2_GATE_LABEL"] = label
    rc = run_powershell(_copy_script("wait_excel_ready.ps1", downloads), env=env)
    if rc != 0:
        raise ExcelNotReadyError(
            f"Excel not ready ({label}) after {opts.get('ready_gate_timeout_seconds') or 600}s - see wait_excel_ready_log.txt"
        )


SHEET_REGEX = {
    "BOB": r"(?i)^BOB\b", "PrivateCompany3BOB": r"(?i)^PrivateCompany3\s*BOB", "Inception Sales": r"(?i)^Inception\s*Sales",
    "PC2 Trans": r"(?i)^PC2\s*Trans", "PrivateCompany8 Trans": r"(?i)^PrivateCompany8\s*Trans", "PC2 Schedule": r"(?i)^PC2\s*Schedule",
    "PrivateCompany4 BOB": r"(?i)^PrivateCompany4\s*BOB",
}


SHEET_SUMMARY = {
    "BOB": "bob_update_desktop_summary.json", "PrivateCompany3BOB": "privatecompany3_update_desktop_summary.json",
    "Inception Sales": "inception_update_desktop_summary.json", "PC2 Trans": "pc2_trans_update_summary.json",
    "PrivateCompany8 Trans": "privatecompany8_trans_update_summary.json", "PC2 Schedule": "pc2_schedule_update_summary.json",
    "PrivateCompany4 BOB": "privatecompany4_update_desktop_summary.json",
}


def verify_rows(opts, sheet: str, expected) -> None:
    """Read-only: the pasted sheet's last data row must match the source file's row count."""
    if expected is None or not opts.get("verify_rows", True):
        return
    downloads = Path(opts["downloads"])
    env = dict(_ps_env(opts))
    env.update({"VERIFY_SHEET_REGEX": SHEET_REGEX[sheet], "VERIFY_EXPECTED_ROWS": str(int(expected)),
                "VERIFY_LABEL": sheet})
    vpath = downloads / "verify_sheet_rows_summary.json"
    try:
        vpath.unlink()
    except OSError:
        pass
    env["VERIFY_SUMMARY"] = str(vpath)
    rc = run_powershell(_copy_script("verify_sheet_rows.ps1", downloads), env=env)
    v = _read_json(vpath)
    before = _read_summary(downloads / SHEET_SUMMARY[sheet]).get("oldLast")
    opts.setdefault("_sheet_rows", {})[sheet] = {
        "tab": v.get("sheet"), "before_last_row": before, "after_last_row": v.get("lastRow"),
        "data_rows": v.get("dataRows"), "source_rows": int(expected), "verified": rc == 0,
    }
    if rc != 0:
        raise RuntimeError(f"{sheet}: post-paste row check failed (exit {rc}) - see verify_sheet_rows_log.txt; NOT saving")


def step_pause(opts, why: str) -> None:
    secs = int(opts.get("step_pause_seconds") or 0)
    if secs > 0:
        log.info("Pause %ss (%s)", secs, why)
        time.sleep(secs)


def preflight(opts, label: str) -> dict:
    """Excel running + Test PC2 open + not read-only + nobody else in it (waits; see preflight.ps1)."""
    downloads = Path(opts["downloads"])
    summary_path = downloads / "preflight_summary.json"
    try:
        summary_path.unlink()
    except OSError:
        pass
    env = dict(_ps_env(opts))
    env.update({
        "PC2_GATE_LABEL": label,
        "PREFLIGHT_SUMMARY": str(summary_path),
        "INUSE_RECHECK_SECONDS": str(int(opts.get("in_use_recheck_seconds") or 120)),
        "INUSE_MAX_WAIT_SECONDS": str(int(opts.get("in_use_max_wait_seconds") or 1200)),
    })
    log.info("=== Preflight (%s): Excel + Test PC2 open, not read-only, no other editors ===", label)
    rc = run_powershell(_copy_script("preflight.ps1", downloads), env=env)
    info = _read_json(summary_path)
    if rc == 4:
        raise WorkbookInUseError(f"Test PC2 {info.get('message') or 'workbook in use'} - run skipped, nothing pasted")
    if rc != 0:
        raise ExcelNotReadyError(f"Preflight failed ({label}): {info.get('message') or f'exit {rc}'}")
    log.info("PREFLIGHT OK (%s): users=%s read_only=%s", label,
             [u.get("name") for u in info.get("users") or []], info.get("read_only"))
    return info


# ------------------------------------------------------------------ browser downloads
def _downloads_enabled(cfg, opts) -> bool:
    return not opts.get("paste_only") and get_bool(cfg, "browser", "auto_download", True)


def _stale_allowed(cfg) -> bool:
    return get_bool(cfg, "privatecompany6", "allow_stale_fallback", get_bool(cfg, "browser", "allow_stale_fallback", False))


def _saleslog_fallback_ok(cfg, downloads: Path) -> bool:
    """Master Saleslog ONLY (Claude 2026-11-17, Owner's overnight OK to fix chain stoppers): when PrivateCompany1's FTP view
    is down ("Your FTP has not been setup"), use the newest master_sales_log zip/csv already in Downloads if it is
    at most [privatecompany1] saleslog_stale_fallback_hours old (0 = off). The FTP file itself is often 2+ days old over a
    weekend, so a same-day local copy is no staler than normal. It still goes through guard_saleslog (rows / drop)."""
    hrs = get_int(cfg, "privatecompany1", "saleslog_stale_fallback_hours", 0)
    if hrs <= 0:
        return False
    cands = [p for p in (privatecompany6.newest_matching(downloads, ["master_sales_log*.zip"]),
                         downloads / "master_sales_log.csv") if p and p.is_file()]
    if not cands:
        log.warning("SALESLOG FALLBACK: no local master_sales_log zip/csv in %s", downloads)
        return False
    newest = max(cands, key=lambda p: p.stat().st_mtime)
    age_h = (time.time() - newest.stat().st_mtime) / 3600
    ok = age_h <= hrs
    log.warning("SALESLOG FALLBACK %s: newest local copy %s is %.1fh old (limit %sh)",
                "USED" if ok else "REFUSED", newest.name, age_h, hrs)
    return ok


def _fresh_source(kind: str, cfg, opts) -> Path | None:
    """Fresh, guarded browser download for kind (cached per attempt).

    Returns None when downloads are off (paste-only / auto_download=false) or when the
    download failed and allow_stale_fallback=true. Otherwise a failed download raises,
    so the sheet is never pasted from an old file by accident.
    """
    cache = opts.setdefault("_fresh", {})
    if kind in cache:
        return cache[kind]["file"]
    if not _downloads_enabled(cfg, opts):
        return None
    label, sheet = DOWNLOAD_LABELS[kind]
    try:
        res = bd.DOWNLOADERS[kind](cfg, Path(opts["downloads"]))
    except Exception as exc:  # noqa: BLE001
        log.error("DOWNLOAD FAILED - %s: %s", label, exc)
        if kind != "privatecompany4" and get_bool(cfg, "browser", "allow_stale_fallback", False):
            log.warning("allow_stale_fallback=true -> %s will use the newest EXISTING file (stale)", sheet)
            cache[kind] = {"file": None, "error": str(exc)}
            return None
        if kind == "inception" and _saleslog_fallback_ok(cfg, Path(opts["downloads"])):
            cache[kind] = {"file": None, "error": str(exc), "stale": True}
            return None
        raise RuntimeError(f"{label} download failed - NOT pasting {sheet}: {exc}") from exc
    log.info(
        "DOWNLOAD OK - %s: %s (%s rows, %s, %ss)",
        label, Path(res["file"]).name, res.get("rows"), res.get("mode"), res.get("seconds"),
    )
    cache[kind] = res
    return Path(res["file"])


# ------------------------------------------------------------------ PrivateCompany6 downloads
SCHEDULE_COLUMNS = ["loan_id", "customer_first_name", "customer_last_name", "payment_amount",
                    "payment_date", "payment_method", "initiated_by"]


def _csv_header(path: Path) -> list[str]:
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        return [h.strip() for h in next(csv.reader(fh), [])]


def _bob_guard(path: Path, cfg) -> int:
    """PrivateCompany2 BOB CSV must look like the Book of Business (header + plausible size, no >25% drop)."""
    hdr = [h.lower() for h in _csv_header(path)]
    rows = _csv_rows(path) or 0
    lo = get_int(cfg, "privatecompany6", "bob_min_rows", 30000)
    problems = []
    if "loan" not in hdr or "loan dpd" not in hdr:
        problems.append(f"header missing Loan / Loan DPD ({hdr[:4]})")
    if rows < lo:
        problems.append(f"{rows} rows < min {lo}")
    bd._drop_check("bob", rows, get_int(cfg, "browser", "max_drop_pct", 25), problems)
    log.info("BOB GUARD: %s rows, %s columns (min %s)", rows, len(hdr), lo)
    if problems:
        bad = bd._reject(path)
        raise RuntimeError("BOB GUARD FAILED - not pasting: " + "; ".join(problems) + f" (file -> {bad.name})")
    bd._save_history("bob", rows, path)
    return rows


def _schedule_guard(path: Path) -> int:
    hdr = [h.lower() for h in _csv_header(path)]
    rows = _csv_rows(path) or 0
    if hdr[:7] != SCHEDULE_COLUMNS:
        bad = bd._reject(path)
        raise RuntimeError(f"PC2 Schedule GUARD FAILED - unexpected columns {hdr[:7]} (file -> {bad.name})")
    if rows == 0:
        log.warning("PC2 Schedule CSV has 0 data rows (pasting it anyway - may be a no-payments day)")
    log.info("PC2 Schedule GUARD OK: %s rows, columns %s", rows, ", ".join(hdr[:7]))
    return rows


def _privatecompany6_download(kind: str, cfg, opts) -> Path:
    downloads = Path(opts["downloads"])
    today = date.today().isoformat()
    if kind == "bob":
        card = get(cfg, "privatecompany6", "bob_card_id")
        dest = downloads / f"query_result_PrivateCompany2_BOB_{today}.csv"
        privatecompany6.download_public_csv(card, dest)
        _bob_guard(dest, cfg)
        return dest
    if kind == "pc2trans":
        card = get(cfg, "privatecompany6", "pc2_trans_card_id")
        days = int(get(cfg, "privatecompany6", "pc2_trans_window_days", "14") or 14)
        begin, end = privatecompany6.pc2_trans_window(days=days)
        dest = downloads / f"query_result_PC2_Trans_{end.isoformat()}.csv"
        params = privatecompany6.date_params(card, {"from_date": begin.isoformat(), "to_date": end.isoformat()})
        privatecompany6.download_public_csv(card, dest, parameters=params)
        _pc2_trans_guard(dest, begin, end, int(get(cfg, "privatecompany6", "pc2_trans_max_rows", "200000") or 200000))
        return dest
    if kind == "schedule":
        card = get(cfg, "privatecompany6", "pc2_schedule_card_id")
        if not card:
            raise ValueError("pc2_schedule_card_id missing in config")
        dest = downloads / f"query_result_PC2_Schedule_{today}.csv"
        privatecompany6.download_public_csv(card, dest)
        _schedule_guard(dest)
        return dest
    raise ValueError(kind)


def _privatecompany6_source(kind: str, cfg, opts) -> Path:
    """Fresh PrivateCompany6 CSV (cached per attempt). Full runs NEVER fall back to an older CSV unless
    allow_stale_fallback=true; paste-only uses the newest existing CSV on purpose."""
    downloads = Path(opts["downloads"])
    label, sheet = PRIVATECOMPANY6_LABELS[kind]
    if opts.get("paste_only"):
        found = privatecompany6.newest_matching(downloads, PRIVATECOMPANY6_PATTERNS[kind])
        if not found:
            raise FileNotFoundError(f"No {sheet} CSV in Downloads (paste_only)")
        log.info("%s: paste-only -> using existing %s", sheet, found.name)
        return found
    cache = opts.setdefault("_fresh", {})
    if kind in cache and cache[kind].get("file"):
        return Path(cache[kind]["file"])
    t0 = time.time()
    try:
        dest = _privatecompany6_download(kind, cfg, opts)
    except Exception as exc:  # noqa: BLE001
        log.error("DOWNLOAD FAILED - %s: %s", label, exc)
        if _stale_allowed(cfg):
            found = privatecompany6.newest_matching(downloads, PRIVATECOMPANY6_PATTERNS[kind])
            if found:
                log.warning("allow_stale_fallback=true -> %s uses EXISTING %s (stale)", sheet, found.name)
                cache[kind] = {"file": found, "stale": True}
                return found
        raise RuntimeError(f"{label} download failed - NOT pasting {sheet} (no stale fallback): {exc}") from exc
    rows = _csv_rows(dest)
    cache[kind] = {"file": dest, "rows": rows, "seconds": round(time.time() - t0, 1)}
    log.info("DOWNLOAD OK - %s: %s (%s rows, %ss)", label, dest.name, rows, cache[kind]["seconds"])
    return dest


def predownload(cfg, opts) -> list[dict]:
    """Download (and guard) EVERY source before any Excel paste: PrivateCompany5 PrivateCompany3, PrivateCompany1 Saleslog, PrivateCompany1 Finance,
    PrivateCompany6 BOB, PC2 Trans (date-window guard), PC2 Schedule. Any failure stops the attempt before pasting."""
    out = []
    for k in ("privatecompany3", "inception", "privatecompany8", "ita"):
        if k == "privatecompany3" and opts.get("skip_privatecompany3"):
            log.info("PrivateCompany3 export SKIPPED (--skip-privatecompany3): PrivateCompany3BOB was already updated today; the tab is left as it is")
            continue
        _fresh_source(k, cfg, opts)
        res = opts.get("_fresh", {}).get(k)
        if res:
            out.append(res)
    for k in ("bob", "pc2trans", "schedule"):
        _privatecompany6_source(k, cfg, opts)
        out.append(opts["_fresh"][k])
    _predownload_tagged(cfg, opts)
    _predownload_privatecompany4(cfg, opts)
    return out


def _predownload_tagged(cfg, opts) -> None:
    """TagDataLog pull - NON-FATAL (Owner 2026-10-31): a failure is a warning; the 'tagged' step then keeps the old tab."""
    try:
        if os.environ.get("PC2_TAGGED_FORCE_FAIL") == "download":
            raise RuntimeError("TEST: forced TagDataLog download failure (PC2_TAGGED_FORCE_FAIL=download)")
        _fresh_source("tagged", cfg, opts)
    except Exception as exc:  # noqa: BLE001
        log.warning("TAGGED RECORDS download failed - will keep the existing Tagged Records tab: %s", exc)
        opts.setdefault("_fresh", {})["tagged"] = {"file": None, "error": str(exc)}


def _predownload_privatecompany4(cfg, opts) -> None:
    """PrivateCompany4 BOB pull - NON-FATAL in full runs: a failure skips PrivateCompany4 BOB, sends a Bot_Report email alert, and keeps the old tab."""
    try:
        if os.environ.get("PC2_PRIVATECOMPANY4_FORCE_FAIL") == "download":
            raise RuntimeError("TEST: forced PrivateCompany4 download failure (PC2_PRIVATECOMPANY4_FORCE_FAIL=download)")
        _fresh_source("privatecompany4", cfg, opts)
    except Exception as exc:  # noqa: BLE001
        log.warning("PRIVATECOMPANY4 BOB download failed - will keep the existing PrivateCompany4 BOB tab: %s", exc)
        opts.setdefault("_fresh", {})["privatecompany4"] = {"file": None, "error": str(exc), "exc": exc}


def run_downloads(kinds: list[str], config_path: Path | None = None, headed: bool = False) -> list[dict]:
    """Download-only test: no Excel, no paste, no Save."""
    cfg = load_config(config_path)
    if headed:
        if not cfg.has_section("browser"):
            cfg.add_section("browser")
        cfg.set("browser", "headless", "false")
    opts = as_run_options(cfg, {"paste_only": False})
    results = []
    failures = []
    for k in kinds:
        if k not in bd.DOWNLOADERS:
            raise ValueError(f"Unknown download {k}; choose from {', '.join(bd.DOWNLOADERS)}")
        label = DOWNLOAD_LABELS[k][0]
        log.info("=== Download only: %s ===", label)
        try:
            res = bd.DOWNLOADERS[k](cfg, Path(opts["downloads"]))
            results.append(res)
            log.info("DOWNLOAD OK - %s: %s rows=%s mode=%s total=%ss",
                     label, Path(res["file"]).name, res.get("rows"), res.get("mode"), res.get("seconds"))
        except Exception as exc:  # noqa: BLE001
            log.error("DOWNLOAD FAILED - %s: %s", label, exc)
            failures.append(f"{label}: {exc}")
    summary = BOT_ROOT / "logs" / "download_only_summary.json"
    summary.parent.mkdir(parents=True, exist_ok=True)
    summary.write_text(json.dumps({"results": results, "failures": failures}, indent=2, default=str), encoding="utf-8")
    if failures:
        raise RuntimeError("Download failures: " + " | ".join(failures))
    return results


# ------------------------------------------------------------------ Excel steps
def _read_summary(summary_path: Path) -> dict:
    return _read_json(summary_path) if summary_path.is_file() else {}


def _read_summary_stamp(summary_path: Path, keys: tuple[str, ...] = ("newSheetName", "newName", "sheet")) -> str | None:
    data = _read_summary(summary_path)
    for k in keys:
        v = data.get(k)
        if v:
            return str(v)
    return None


def _sheet_rows(summary_path: Path):
    data = _read_summary(summary_path)
    for k in ("newDataRows", "dataRows", "rows", "newCount"):
        if data.get(k) not in (None, ""):
            return data.get(k)
    return None


def _log_sheet_done(label: str, stamp: str | None, extra: str = "") -> None:
    if stamp:
        log.info("SHEET DONE: %s -> %s%s", label, stamp, f" ({extra})" if extra else "")
    else:
        log.info("SHEET DONE: %s%s", label, f" ({extra})" if extra else "")


def prep_excel(opts) -> None:
    """Disable Autosave + set Calculation=manual. Does not Quit Excel."""
    downloads = Path(opts["downloads"])
    for name in ("disable_autosave.ps1", "excel_prep_manual.ps1"):
        script = _copy_script(name, downloads)
        rc = run_powershell(script)
        if rc != 0:
            log.warning("%s exited %s (continuing)", name, rc)
    log.info("Excel prep done (AutoSave off, Calculation=manual)")


def final_save(opts) -> dict:
    """ensure BD/BE + A2 Keep -> calc_full -> pause + READY gate -> Cron fit -> READY gate -> final_save_once.ps1
    (wait calc+Ready -> settle -> local SAFETY COPY -> Save with lock/conflict retries -> verify Keep/BE still there)."""
    downloads = Path(opts["downloads"])
    env = _ps_env(opts)
    pre_calc = int(opts.get("pre_calc_settle_seconds") or 0)
    if pre_calc > 0:
        log.info("Waiting %ss before recalc (run.pre_calc_settle_seconds)", pre_calc)
        time.sleep(pre_calc)

    # 2026-11-11 (Owner): BOB paste already refills BD/BE when they exist, but a later Save/OneDrive
    # revert (seen 11/11 12:35) can drop them and strip * BE="Keep" from PC2 1 + Dialer!A2. Put them
    # back before CalculateFull + Cron fit so LIST_ID_A is fitted to the Keep spill, then verify after Save.
    log.info("=== Ensure BOB BD/BE and PC2 1 + Dialer A2 Keep filter (before calc/fit) ===")
    keep_summary = downloads / "ensure_dialer_keep_summary.json"
    try:
        keep_summary.unlink()
    except OSError:
        pass
    kenv = dict(env)
    kenv["ENSURE_KEEP_SUMMARY"] = str(keep_summary)
    rc = run_powershell(_copy_script("ensure_dialer_keep.ps1", downloads), env=kenv)
    if rc != 0:
        raise RuntimeError(
            f"ensure_dialer_keep failed exit={rc} - NOT calculating or saving; see ensure_dialer_keep_log.txt"
        )
    kinfo = _read_json(keep_summary)
    log.info(
        "DIALER KEEP OK: BOB='%s' last_row=%s actions=%s",
        kinfo.get("bob"), kinfo.get("last_row"), "; ".join(kinfo.get("actions") or []) or "already present",
    )
    excel_gate(opts, "after ensure dialer keep, before CalculateFull")

    log.info("=== Calculation automatic + CalculateFull ===")
    rc = run_powershell(_copy_script("calc_full.ps1", downloads), env=env)
    if rc != 0:
        raise RuntimeError(f"calc_full failed exit={rc}")
    pause = int(opts.get("post_calc_pause_seconds") or 0)
    if pause > 0:
        log.info("Pause %ss after CalculateFull (run.post_calc_pause_seconds)", pause)
        time.sleep(pause)
    excel_gate(opts, "after CalculateFull, before Cron fit")
    if opts.get("_dealer_applied"):  # 2026-10-31: log dropped loans; over the limit = original formula back (before the fit)
        dealer_check(opts)
        excel_gate(opts, "after the privatecompany2 dealer check, before Cron fit")

    # REQUIRED step (Owner 2026-10-07): a failed / unverified Cron fit fails the attempt (whole-run retry applies)
    if not opts.get("cron_fit_after_calc"):
        log.warning("run.cron_fit_after_calc=false is ignored - the Cron/Dialer fit is a required step")
    log.info("=== Cron/Dialer dependent-column fit to A2 spill height (REQUIRED; column A never written) ===")
    cenv = dict(env)
    if opts.get("cron_fit_sheets"):
        cenv["CRON_FIT_SHEETS"] = opts["cron_fit_sheets"]
    fit_summary = downloads / "fit_cron_dependents_summary.json"
    try:
        fit_summary.unlink()
    except OSError:
        pass
    rc = run_powershell(_copy_script("fit_cron_dependents.ps1", downloads), env=cenv)
    opts["_cron_rows"] = _cron_rows(fit_summary)
    if rc != 0:
        bad = [k for k, v in opts["_cron_rows"].items() if not v.get("verified")]
        raise RuntimeError(f"Cron dependent fit/verify FAILED exit={rc} (sheets: {', '.join(bad) or 'see log'}) - "
                           "NOT saving; see fit_cron_dependents_log.txt")
    def _fit_entry_optional(item: str) -> bool:
        parts = [p.strip() for p in item.split("|") if p.strip()]
        return any(p.lower() == "optional" for p in parts[1:])

    want = [x.split("|")[0].strip() for x in (opts.get("cron_fit_sheets") or "").split(",") if x.strip()]
    optional = {x.split("|")[0].strip() for x in (opts.get("cron_fit_sheets") or "").split(",") if x.strip() and _fit_entry_optional(x)}
    missing = [w for w in want if not (opts["_cron_rows"].get(w) or {}).get("verified") and w not in optional]
    if missing:
        raise RuntimeError(f"Cron fit not verified for: {', '.join(missing)} - NOT saving")
    cron = "ok"
    bits = []
    for k, v in opts["_cron_rows"].items():
        if v.get("skipped"):
            bits.append(f"{k} skipped ({v.get('skip_reason') or 'optional sheet not found'})")
        else:
            bits.append(f"{k} {v['before_last_row']}->{v['after_last_row']} ({v.get('mode')} {v['spill_last_row']})")
    log.info("CRON FIT DONE + VERIFIED: %s", "; ".join(bits))
    _soft_cron_fit(opts, downloads, env)  # 2026-11-18: PrivateCompany3 0 / 0 Pay PC2 - never raises
    step_pause(opts, "after Cron fit")
    excel_gate(opts, "after Cron fit, before final Save")
    tag_guard(opts)  # blocks the Save if a tag is missing (also covers single-sheet modes)

    settle = int(opts.get("pre_save_settle_seconds") or 0)
    summary_path = downloads / "final_save_summary.json"
    try:
        summary_path.unlink()
    except OSError:
        pass
    senv = dict(env)
    senv.update({
        "PRE_SAVE_SETTLE_SECONDS": str(settle),
        "SAFETY_COPY_DIR": str(opts.get("safety_copy_dir") or ""),
        "SAFETY_COPY_KEEP": str(int(opts.get("safety_copy_keep") or 3)),
        "READY_TIMEOUT_SECONDS": str(int(opts.get("ready_timeout_seconds") or 900)),
        "SAVE_RETRY_WINDOW_SECONDS": str(int(opts.get("save_retry_window_seconds") or 300)),
        "SAVE_RETRY_INTERVAL_SECONDS": str(int(opts.get("save_retry_interval_seconds") or 30)),
        "FINAL_SAVE_SUMMARY": str(summary_path),
    })
    log.info(
        "=== Final Save (Test PC2 only; AutoSave stays off): wait calc+Ready -> settle %ss -> local safety copy -> Save ===",
        settle,
    )
    opts["_final_save_started"] = True
    rc = run_powershell(_copy_script("final_save_once.ps1", downloads), env=senv)
    info = _read_json(summary_path)
    copy = info.get("safety_copy")
    opts["_safety_copy"] = copy
    if rc in (SAVE_RC_CRASH_DURING_SAVE, SAVE_RC_CRASH_DURING_COPY, SAVE_RC_CRASH_BEFORE_COPY):
        if rc == SAVE_RC_CRASH_DURING_SAVE:
            where = f"refreshed copy at {copy}" if copy else "NO safety copy was written"
            msg = f"EXCEL CRASHED DURING SAVE - {where}"
        elif rc == SAVE_RC_CRASH_DURING_COPY:
            msg = "EXCEL CRASHED DURING SAFETY COPY - no refreshed copy written; OneDrive workbook unchanged"
        else:
            msg = f"EXCEL CRASHED before the safety copy ({info.get('phase') or 'final save prep'}) - nothing saved"
        log.error(msg)
        raise ExcelCrashedError(msg, rc, copy)
    if rc != 0:
        raise SaveStepError(
            f"final_save_once failed exit={rc} ({info.get('message') or 'see final_save_once_log.txt'})"
            + (f" - refreshed copy at {copy}" if copy else "")
        )
    if copy:
        log.info("SAFETY COPY: %s (%s bytes)", copy, info.get("safety_copy_bytes"))
    log.info("WORKBOOK LEFT OPEN (final Save never closes Test PC2 or Excel)")
    log.info("FINAL SAVE DONE (save %ss, %s attempt(s))", info.get("save_seconds"), info.get("save_attempts") or 1)
    return {
        "step": "final_save", "ok": True, "settle_seconds": settle, "cron_fit": cron,
        "safety_copy": copy, "save_seconds": info.get("save_seconds"), "save_attempts": info.get("save_attempts") or 1,
    }


def refresh_bob(cfg, opts) -> dict:
    downloads = Path(opts["downloads"])
    dest = _privatecompany6_source("bob", cfg, opts)
    script = _copy_script("update_bob_desktop.ps1", downloads)
    rc = run_powershell(script, env={"BOB_CSV": str(dest)})
    if rc != 0:
        raise RuntimeError(f"BOB paste failed exit={rc}")
    sp = downloads / "bob_update_desktop_summary.json"
    stamp = _read_summary_stamp(sp)
    verify_rows(opts, "BOB", _csv_rows(dest))
    _log_sheet_done("BOB", stamp, str(dest.name))
    return {"sheet": "BOB", "stamp": stamp, "csv": str(dest), "rows": _sheet_rows(sp) or _csv_rows(dest), "ok": True}


def refresh_privatecompany3(cfg, opts) -> dict:
    downloads = Path(opts["downloads"])
    found = _fresh_source("privatecompany3", cfg, opts)
    rows = (opts.get("_fresh", {}).get("privatecompany3") or {}).get("rows")
    if not found:
        found = privatecompany6.newest_matching(
            downloads,
            ["PRIVATECOMPANY3MasterAccountExport*.xlsx", "PRIVATECOMPANY3 Master Account Export*.xlsx"],
        )
        if not found:
            raise FileNotFoundError(
                "No PRIVATECOMPANY3 export in Downloads (paste-only / stale fallback found nothing)."
            )
        log.warning("PrivateCompany3: using EXISTING export %s (not downloaded this run)", found.name)
        rows = bd.guard_privatecompany3(found, cfg, bd.browser_settings(cfg, downloads)).get("rows")
    script = _copy_script("update_privatecompany3_desktop.ps1", downloads)
    rc = run_powershell(script, env={"PRIVATECOMPANY3_XLSX": str(found)})
    if rc != 0:
        raise RuntimeError(f"PrivateCompany3 paste failed exit={rc}")
    stamp = _read_summary_stamp(downloads / "privatecompany3_update_desktop_summary.json")
    verify_rows(opts, "PrivateCompany3BOB", rows)
    _log_sheet_done("PrivateCompany3BOB", stamp, str(found.name))
    return {"sheet": "PrivateCompany3BOB", "stamp": stamp, "export": str(found), "rows": rows, "ok": True}


def refresh_inception(cfg, opts) -> dict:
    downloads = Path(opts["downloads"])
    import zipfile

    csv_path = downloads / "master_sales_log.csv"
    fresh = _fresh_source("inception", cfg, opts)
    rows = (opts.get("_fresh", {}).get("inception") or {}).get("rows")
    zip_path = None if fresh else privatecompany6.newest_matching(downloads, ["master_sales_log*.zip"])
    if fresh:
        csv_path = fresh
    elif zip_path and (not csv_path.is_file() or zip_path.stat().st_mtime > csv_path.stat().st_mtime):
        log.info("Unzipping %s", zip_path)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            target = next((n for n in names if n.lower().endswith("master_sales_log.csv")), None)
            if not target:
                target = next((n for n in names if n.lower().endswith(".csv")), None)
            if not target:
                raise FileNotFoundError(f"No CSV inside {zip_path}")
            with zf.open(target) as src, open(csv_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
    if not csv_path.is_file():
        raise FileNotFoundError(
            "No master_sales_log.csv/zip in Downloads (paste-only / stale fallback found nothing)."
        )
    if not fresh:
        log.warning("Inception: using EXISTING %s (not downloaded this run)", csv_path.name)
        rows = bd.guard_saleslog(csv_path, cfg, bd.browser_settings(cfg, downloads)).get("rows")
    script = _copy_script("update_inception_desktop.ps1", downloads)
    rc = run_powershell(script, env={"INCEPTION_CSV": str(csv_path)})
    if rc != 0:
        raise RuntimeError(f"Inception paste failed exit={rc}")
    stamp = _read_summary_stamp(downloads / "inception_update_desktop_summary.json")
    verify_rows(opts, "Inception Sales", rows)
    _log_sheet_done("Inception Sales", stamp, str(csv_path.name))
    return {"sheet": "Inception Sales", "stamp": stamp, "csv": str(csv_path), "rows": rows, "ok": True}


def _soft_cron_fit(opts, downloads: Path, env: dict) -> dict:
    """2026-11-18 (Owner OK, Ops Lead's new tabs): best-effort Cron/Dialer fit for run.cron_fit_soft_sheets
    (default 'PrivateCompany3 0|spill|optional, 0 Pay PC2|spill|optional'). Same fit_cron_dependents.ps1 as the required
    fit (A2 spill height -> row-2 dependent formulas filled down / cleared below; column A and spill formulas
    never written), with its own log + summary in Downloads. NEVER raises: any failure is a warning and the
    refresh continues exactly as it did before this step existed."""
    sheets = str(opts.get("cron_fit_soft_sheets") or "").strip()
    if not sheets:
        return {}
    log.info("=== SOFT Cron fit (fail-safe; errors logged, run continues): %s ===", sheets)
    try:
        summ = downloads / "fit_cron_soft_summary.json"
        try:
            summ.unlink()
        except OSError:
            pass
        senv = dict(env)
        senv.update({
            "CRON_FIT_SHEETS": sheets,
            "CRON_FIT_LOG_PATH": str(downloads / "fit_cron_soft_log.txt"),
            "CRON_FIT_SUMMARY_PATH": str(summ),
        })
        rc = run_powershell(_copy_script("fit_cron_dependents.ps1", downloads), env=senv)
        rows = _cron_rows(summ)
        opts["_cron_soft_rows"] = rows
        bits = []
        for k, v in rows.items():
            if v.get("skipped"):
                bits.append(f"{k} skipped ({v.get('skip_reason') or 'not found'})")
            elif v.get("verified"):
                bits.append(f"{k} {v.get('before_last_row')}->{v.get('after_last_row')} (spill {v.get('spill_last_row')})")
            else:
                bits.append(f"{k} NOT fitted ({v.get('error') or 'see log'})")
        if rc != 0:
            log.warning("SOFT CRON FIT FAILED exit=%s - continuing (refresh unaffected): %s; see fit_cron_soft_log.txt",
                        rc, "; ".join(bits) or "no summary")
        else:
            log.info("SOFT CRON FIT DONE + VERIFIED: %s", "; ".join(bits))
        return rows
    except Exception as exc:  # noqa: BLE001 - fail-safe by design
        log.warning("SOFT CRON FIT ERROR (%s) - continuing (refresh unaffected)", exc)
        return {}


def _cron_rows(path: Path) -> dict:
    """Per Cron/Dialer sheet: spill last row, dependents' last row before -> after, verified flag."""
    out: dict = {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return out
    if isinstance(data, dict):
        data = [data]
    for r in data or []:
        deps = r.get("dependents") or []
        if isinstance(deps, dict):
            deps = [deps]
        out[r.get("sheet")] = {
            "mode": (r.get("mode") or "spill") + (f"={r.get('keyCol')}" if r.get("mode") == "key" else ""),
            "spill_last_row": r.get("verifySpillLastRow") or r.get("spillLastRow"),
            "before_last_row": max((d.get("before") or 0) for d in deps) if deps else None,
            "after_last_row": max((d.get("verifiedLast") or d.get("after") or 0) for d in deps) if deps else None,
            "dependent_cols": len(deps),
            "verified": bool(r.get("verified") or r.get("skipped")),
            "skipped": bool(r.get("skipped")),
            "skip_reason": r.get("skip_reason") or "",
            "error": r.get("error"),
        }
    return out


def _pc2_trans_guard(csv_path: Path, begin, end, max_rows: int) -> tuple[int, str, str]:
    """Fail BEFORE paste if the PC2 Trans CSV is unfiltered / out of window."""
    from datetime import timedelta

    rows, mn, mx = privatecompany6.csv_date_stats(csv_path, 0)
    size = csv_path.stat().st_size
    log.info(
        "PC2 Trans CSV check: rows=%s dates %s..%s size=%s bytes (window %s..%s, cap %s rows)",
        rows, mn, mx, size, begin, end, max_rows,
    )
    problems = []
    if rows == 0:
        problems.append("CSV has 0 data rows")
    if rows > max_rows:
        problems.append(f"{rows} rows > cap {max_rows} (date filter probably not applied)")
    lo_ok = (begin - timedelta(days=1)).isoformat()
    hi_ok = (end + timedelta(days=1)).isoformat()
    if mn and mn < lo_ok:
        problems.append(f"earliest Transaction Date {mn} is before window start {begin}")
    if mx and mx > hi_ok:
        problems.append(f"latest Transaction Date {mx} is after window end {end}")
    if problems:
        msg = "PC2 Trans GUARD FAILED - not pasting: " + "; ".join(problems) + f" [{csv_path}]"
        log.error(msg)
        raise RuntimeError(msg)
    log.info("PC2 Trans GUARD OK")
    return rows, mn or "", mx or ""


def refresh_pc2_trans(cfg, opts) -> dict:
    downloads = Path(opts["downloads"])
    days = int(get(cfg, "privatecompany6", "pc2_trans_window_days", "14") or 14)
    max_rows = int(get(cfg, "privatecompany6", "pc2_trans_max_rows", "200000") or 200000)
    begin, end = privatecompany6.pc2_trans_window(days=days)
    dest = _privatecompany6_source("pc2trans", cfg, opts)
    rows, mn, mx = _pc2_trans_guard(dest, begin, end, max_rows)
    script = _copy_script("update_pc2_trans_desktop.ps1", downloads)
    rc = run_powershell(script, env={"PC2TRANS_CSV": str(dest)})
    if rc != 0:
        raise RuntimeError(f"PC2 Trans paste failed exit={rc}")
    stamp = _read_summary_stamp(downloads / "pc2_trans_update_summary.json")
    verify_rows(opts, "PC2 Trans", rows)
    _log_sheet_done("PC2 Trans", stamp, f"{dest.name} rows={rows} {mn}..{mx}")
    return {"sheet": "PC2 Trans", "stamp": stamp, "csv": str(dest), "rows": rows, "from": str(begin), "to": str(end), "ok": True}


def refresh_privatecompany8(cfg, opts) -> dict:
    """PrivateCompany8 Trans from a fresh PrivateCompany1 Finance Pmts only CSV (2-week window)."""
    downloads = Path(opts["downloads"])
    found = _fresh_source("privatecompany8", cfg, opts)
    rows = (opts.get("_fresh", {}).get("privatecompany8") or {}).get("rows")
    if not found:
        found = privatecompany6.newest_matching(
            downloads,
            ["FinancePmtsonly*.csv", "FinancePmts*.csv"],
        )
        if not found:
            raise FileNotFoundError(
                "No Finance Pmts CSV in Downloads (paste-only / stale fallback found nothing)."
            )
        log.warning("PrivateCompany8: using EXISTING %s (not downloaded this run)", found.name)
        start, end = bd.finance_window(cfg)
        rows = bd.guard_finance(found, cfg, bd.browser_settings(cfg, downloads), start, end, None,
                                strict_window=False).get("rows")
    script = _copy_script("update_privatecompany8_trans_desktop.ps1", downloads)
    rc = run_powershell(script, env={"AUTH_CSV": str(found)})
    if rc != 0:
        raise RuntimeError(f"PrivateCompany8 Trans paste failed exit={rc}")
    stamp = _read_summary_stamp(downloads / "privatecompany8_trans_update_summary.json")
    verify_rows(opts, "PrivateCompany8 Trans", rows)
    _log_sheet_done("PrivateCompany8 Trans", stamp, str(found.name))
    return {"sheet": "PrivateCompany8 Trans", "stamp": stamp, "csv": str(found), "rows": rows, "ok": True}


def refresh_ita(cfg, opts) -> dict:
    """Inception Transaction Auth: delete rows dated yesterday..today, append that window's Finance Pmts
    export, extend Q. Older rows untouched (Owner 2026-10-14). No Save here (final_save does it)."""
    downloads = Path(opts["downloads"])
    found = _fresh_source("ita", cfg, opts)
    start, end = bd.ita_window(cfg)
    if not found:
        raise RuntimeError("Inception Transaction Auth needs a fresh yesterday..today export - not using an old file")
    script = _copy_script("update_inception_txn_auth_desktop.ps1", downloads)
    rc = run_powershell(script, env={"ITA_CSV": str(found), "ITA_START": start.isoformat(), "ITA_END": end.isoformat()})
    if rc != 0:
        raise RuntimeError(f"Inception Transaction Auth update failed exit={rc} - see inception_txn_auth_update_log.txt")
    s = _read_summary(downloads / "inception_txn_auth_update_summary.json")
    try:
        m = ita_marker(); m.parent.mkdir(parents=True, exist_ok=True)
        m.write_text(f"{datetime.now().isoformat(timespec='seconds')} deleted={s.get('deleted')} added={s.get('added')} "
                     f"last={s.get('newLast')}\n", encoding="utf-8")
    except OSError as exc:
        log.warning("Could not write ITA marker: %s", exc)
    _log_sheet_done("Inception Transaction Auth", s.get("sheet"),
                    f"deleted {s.get('deleted')} added {s.get('added')} last row {s.get('newLast')}")
    return {"sheet": "Inception Transaction Auth", "csv": str(found), "deleted": s.get("deleted"),
            "added": s.get("added"), "ok": True}


def refresh_schedule(cfg, opts) -> dict:
    downloads = Path(opts["downloads"])
    dest = _privatecompany6_source("schedule", cfg, opts)
    script = _copy_script("update_pc2_schedule_desktop.ps1", downloads)
    rc = run_powershell(script, env={"SCHEDULE_CSV": str(dest)})
    if rc != 0:
        raise RuntimeError(f"PC2 Schedule paste failed exit={rc}")
    stamp = _read_summary_stamp(downloads / "pc2_schedule_update_summary.json")
    verify_rows(opts, "PC2 Schedule", _csv_rows(dest))
    _log_sheet_done("PC2 Schedule", stamp, str(dest.name))
    return {"sheet": "PC2 Schedule", "stamp": stamp, "csv": str(dest), "rows": _csv_rows(dest), "ok": True}



def _privatecompany4_skip_reason(exc: BaseException) -> str:
    """Format a plain-English PrivateCompany4 skip reason naming the failure stage and cause."""
    txt = str(exc).strip() or type(exc).__name__
    low = txt.lower()
    cause = getattr(exc, "__cause__", None)
    if isinstance(exc, bd.BlockedError) or isinstance(cause, bd.BlockedError) or any(
        k in low for k in ("recaptcha", "captcha", "puzzle", "i'm not a robot", "2fa", "verification code")
    ):
        return f"PrivateCompany4 BOB skipped — reCAPTCHA puzzle blocked login ({txt})"
    if isinstance(exc, bd.LoginError) or isinstance(cause, bd.LoginError) or any(
        k in low for k in ("login failed", "privatecompany4_config", "credentials")
    ):
        return f"PrivateCompany4 BOB skipped — login failed ({txt})"
    if isinstance(exc, bd.GuardError) or isinstance(cause, bd.GuardError) or "guard failed" in low:
        return f"PrivateCompany4 BOB skipped — export guard failed ({txt})"
    if "paste failed" in low or "row check failed" in low or "privatecompany4_update_desktop" in low:
        return f"PrivateCompany4 BOB skipped — paste failed ({txt})"
    if isinstance(exc, (bd.DownloadError, FileNotFoundError)) or isinstance(cause, bd.DownloadError) or "download" in low:
        return f"PrivateCompany4 BOB skipped — download failed ({txt})"
    return f"PrivateCompany4 BOB skipped — {txt}"


def _resolve_privatecompany4_smtp_config(cfg) -> Path | None:
    raw = (get(cfg, "alerts", "smtp_config", "") if cfg is not None else "").strip()
    candidates = []
    if raw:
        candidates.append(Path(raw))
    candidates.extend([
        BOT_ROOT.parent / "New UI for Bot Test" / "dist" / "Command Center" / "bots" / "Remove Processed Payments Bot" / "config.ini",
        BOT_ROOT.parent / "New UI for Bot Test" / "bots" / "Remove Processed Payments Bot" / "config.ini",
    ])
    for c in candidates:
        if c.is_file():
            return c
    return None


def _smtp_send_mail(host: str, port: int, user: str, password: str, use_tls: bool, msg: EmailMessage) -> None:
    with smtplib.SMTP(host, port, timeout=20) as server:
        server.ehlo()
        if use_tls:
            server.starttls()
            server.ehlo()
        if user and password:
            server.login(user, password)
        server.send_message(msg)


def _send_privatecompany4_skip_alert(cfg, opts: dict, reason: str) -> bool:
    """Send ONE Bot_Report email alert (never SMS) when PrivateCompany4 BOB is skipped. Fail-safe."""
    state = opts.setdefault("_privatecompany4_alert_state", {"sent": False})
    if state.get("sent"):
        return False
    if os.environ.get("PYTEST_CURRENT_TEST") and not opts.get("_allow_test_smtp"):
        log.info("PrivateCompany4 skip alert suppressed in pytest (%s)", reason)
        return False
    try:
        to_email = (get(cfg, "alerts", "to_email", "owner@example.com") if cfg is not None else "") or "owner@example.com"
        cfg_from = (get(cfg, "alerts", "from_email", "") if cfg is not None else "") or ""
        smtp_path = _resolve_privatecompany4_smtp_config(cfg)
        if not smtp_path:
            log.warning("PrivateCompany4 skip alert skipped: Bot_Report SMTP config.ini not found")
            return False
        ep = configparser.RawConfigParser()
        with open(smtp_path, encoding="utf-8-sig") as fh:
            ep.read_file(fh)
        if not ep.has_section("email"):
            log.warning("PrivateCompany4 skip alert skipped: [email] section missing in %s", smtp_path)
            return False
        if ep.get("email", "enabled", fallback="true").strip().lower() in ("0", "false", "no"):
            log.info("PrivateCompany4 skip alert disabled in %s", smtp_path)
            return False
        host = ep.get("email", "smtp_host", fallback="").strip()
        port = int(ep.get("email", "smtp_port", fallback="587").strip() or "587")
        user = ep.get("email", "smtp_user", fallback="").strip()
        password = ep.get("email", "smtp_password", fallback="").strip()
        use_tls = ep.get("email", "use_tls", fallback="true").strip().lower() in ("1", "true", "yes")
        from_email = cfg_from or ep.get("email", "from_email", fallback="bot-report@example.com").strip() or "bot-report@example.com"
        if not host:
            log.warning("PrivateCompany4 skip alert skipped: smtp_host missing in %s", smtp_path)
            return False

        msg = EmailMessage()
        short = reason.split("(", 1)[0].strip()
        msg["Subject"] = f"[PC2 Refresh] {short}"
        msg["From"] = from_email
        msg["To"] = to_email
        now_str = datetime.now().strftime("%Y-%m-%d %I:%M %p %Z").strip()
        msg.set_content(
            f"{reason}\n\n"
            f"Time: {now_str}\n"
            "Impact: Existing 'PrivateCompany4 BOB' sheet was left untouched, and the rest of the refresh / PC2 Cron Chain continued normally.\n"
            f"Status file: {STATUS_FILE}\n"
        )
        _smtp_send_mail(host, port, user, password, use_tls, msg)
        state["sent"] = True
        log.info("PrivateCompany4 skip alert emailed via Bot_Report to %s", to_email)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("PrivateCompany4 skip alert email failed (refresh unaffected): %s", exc)
        return False


def refresh_privatecompany4(cfg, opts) -> dict:
    """PrivateCompany4 BOB from PrivateCompany4 Payments Reports > nonMTM Reports > RPT018 - Delinquent Account Report.
    In full runs (non-blocking by default unless _strict_privatecompany4=True), any failure leaves the existing PrivateCompany4 BOB
    tab untouched, emails Bot_Report to Owner (no SMS), logs a warning, and lets the rest of the refresh continue."""
    downloads = Path(opts["downloads"])
    non_blocking = not bool(opts.get("_strict_privatecompany4"))
    try:
        if os.environ.get("PC2_PRIVATECOMPANY4_FORCE_FAIL") == "download":
            raise RuntimeError("TEST: forced PrivateCompany4 download failure (PC2_PRIVATECOMPANY4_FORCE_FAIL=download)")
        cached = opts.get("_fresh", {}).get("privatecompany4")
        if cached is not None and not cached.get("file"):
            raise (cached.get("exc") or RuntimeError(cached.get("error") or "PrivateCompany4 download failed earlier"))
        found = _fresh_source("privatecompany4", cfg, opts)
        rows = (opts.get("_fresh", {}).get("privatecompany4") or {}).get("rows")
        if not found:
            if opts.get("paste_only"):
                found = privatecompany6.newest_matching(
                    downloads,
                    ["RPT018_*.csv", "PrivateCompany4_BOB_*.*", "*Delinquent*Account*Report*.*"],
                )
                if not found:
                    raise FileNotFoundError(
                        "No PrivateCompany4 BOB export in Downloads (paste-only found nothing)."
                    )
                log.warning("PrivateCompany4: using EXISTING export %s (paste-only)", found.name)
                rows = bd.guard_privatecompany4(found, cfg, bd.browser_settings(cfg, downloads)).get("rows")
            else:
                raise RuntimeError("PrivateCompany4 auto_download is disabled — keeping existing PrivateCompany4 BOB tab")
        summary = downloads / "privatecompany4_update_desktop_summary.json"
        try:
            summary.unlink()
        except OSError:
            pass
        script = _copy_script("update_privatecompany4_bob_desktop.ps1", downloads)
        env = dict(_ps_env(opts))
        env.update({
            "PRIVATECOMPANY4_FILE": str(found),
            "PRIVATECOMPANY4_WORKDIR": str(downloads),
            "PRIVATECOMPANY4_SUMMARY": str(summary),
        })
        rc = run_powershell(script, env=env)
        s = _read_json(summary)
        if rc != 0 or not s.get("ok"):
            raise RuntimeError(f"PrivateCompany4 BOB paste failed exit={rc}: {s.get('error') or 'see privatecompany4_update_desktop_log.txt'}")
        stamp = _read_summary_stamp(summary)
        verify_rows(opts, "PrivateCompany4 BOB", rows)
        _log_sheet_done("PrivateCompany4 BOB", stamp, str(found.name))
        return {"sheet": "PrivateCompany4 BOB", "stamp": stamp, "export": str(found), "rows": rows, "ok": True}
    except Exception as exc:  # noqa: BLE001
        if not non_blocking:
            raise
        msg = _privatecompany4_skip_reason(exc)
        log.warning("WARN %s — keeping existing PrivateCompany4 BOB tab; refresh continues", msg)
        opts["_privatecompany4_warning"] = msg
        _send_privatecompany4_skip_alert(cfg, opts, msg)
        return {"sheet": "PrivateCompany4 BOB", "stamp": None, "rows": None, "ok": True, "warning": msg}

def refresh_tagged(cfg, opts) -> dict:
    """Tagged Records <- PrivateCompany1 TagDataLog ("Take off Autopay", 1/1/2026..today); T/U fitted to the data; tab renamed with
    date/time. NEVER raises (Owner 2026-10-31): on any failure the existing tab is kept as it was (the PowerShell step puts it
    back if it had started writing) and the refresh carries on, so the 5:05 crons are never blocked by this step."""
    downloads = Path(opts["downloads"])
    try:
        if opts.get("paste_only"):
            raise RuntimeError("paste-only run - no fresh TagDataLog download, existing tab kept")
        if os.environ.get("PC2_TAGGED_FORCE_FAIL") == "download":
            raise RuntimeError("TEST: forced TagDataLog download failure (PC2_TAGGED_FORCE_FAIL=download)")
        cached = opts.get("_fresh", {}).get("tagged")
        if cached is not None and not cached.get("file"):
            raise RuntimeError(f"TagDataLog download failed earlier: {cached.get('error')}")
        found = _fresh_source("tagged", cfg, opts)
        if not found:
            raise RuntimeError("no fresh TagDataLog file")
        rows = (opts.get("_fresh", {}).get("tagged") or {}).get("rows")
        summary = downloads / "tagged_records_update_summary.json"
        try:
            summary.unlink()
        except OSError:
            pass
        env = dict(_ps_env(opts))
        env.update({"TAGGED_CSV": str(found), "TAGGED_EXPECTED_ROWS": str(rows or 0), "TAGGED_WORKDIR": str(downloads),
                    "TAGGED_SUMMARY": str(summary)})
        rc = run_powershell(_copy_script("update_tagged_records_desktop.ps1", downloads), env=env)
        s = _read_summary(summary)
        if rc != 0 or not s.get("ok"):
            kept = "put back exactly as it was" if s.get("restored") else ("not touched" if not s.get("touched") else "MAY BE PARTLY CHANGED")
            raise RuntimeError(f"paste step exit {rc}: {s.get('error') or 'see tagged_records_update_log.txt'} (old tab {kept})")
        _log_sheet_done("Tagged Records", s.get("newName"), f"{found.name} rows {s.get('dataRows')}, T/U/V to row {s.get('newLast')}, QuoteId mapped {s.get('vMapped')}"
                        + (f", unmapped policies {s.get('vUnmapped')}" if s.get('vUnmapped') else ""))
        return {"sheet": "Tagged Records", "stamp": s.get("newName"), "csv": str(found), "rows": s.get("dataRows"), "ok": True}
    except Exception as exc:  # noqa: BLE001
        log.warning("WARN TAGGED RECORDS NOT REFRESHED - keeping the existing Tagged Records tab (the crons still skip everyone "
                    "already on it); the refresh continues: %s", exc)
        opts["_tagged_warning"] = str(exc)
        return {"sheet": "Tagged Records", "stamp": None, "rows": None, "ok": True, "warning": str(exc)}


# ------------------------------------------------------------------ p- / Hold+Mod List links (2026-10-31)
_MANAGER_SITE = "https://<tenant>-my.sharepoint.com/personal/<user>/Documents/"
LINK_SOURCES = (  # the three external links in Test PC2 (p- <- [1], Hold+Mod List <- [2] + [3])
    _MANAGER_SITE + "Master%20P-Compilation.xlsx",
    _MANAGER_SITE + "Holding%20List.xlsx",
    _MANAGER_SITE + "PrivateCompany2%20Backouts%20New.xlsx",
)
LINKS_STALE_HOURS = 24
LINKS_PROBE_TIMEOUT = 120
LINKS_UPDATE_TIMEOUT = 180
LINKS_FAST_OPEN_SECONDS = 30   # UpdateLink only when every source opened in the probe within this many seconds
LINKS_READY_WAIT = 300         # after an update timeout: bounded wait for the workbook's Excel to answer Ready again
# Set when UpdateLink timed out in this run: later attempts skip UpdateLink (probe only). Reset by run_pipeline.
_LINKS_UPDATE_BLOCKED: str | None = None


class LinksExcelBusyError(RuntimeError):
    """Raised by _run_attempt (not by refresh_links) when the workbook's Excel is still busy after a links timeout,
    so the existing whole-run retry takes over without the unbounded between-step gate. Excel is never closed."""
# Same list the PC2 Cron Chain export uses (config.json row_checks.privatecompany2_collection.allowed_dealers_lower)
DEALER_ALLOWED = ("privatecompany 2", "privatecompany-2", "privatecompany 3", "privatecompany-3", "2", "3",
                  "store2", "store 2", "store3", "store 3", "priv-2", "priv-2", "priv-3", "priv-3",
                  "<dealer-store-2>", "<dealer-store-3>")
DEALER_MAX_DROP = 10
DEALER_TIMEOUT = 180


def _kill_own_excel(pid_file: Path | None, started: float) -> str:
    """Kill ONLY the Excel PID our probe wrote to pid_file - by PID, after checking it is EXCEL.EXE started by this step."""
    if not pid_file or not pid_file.is_file():
        return "no own Excel PID recorded"
    try:
        pid = int(pid_file.read_text(encoding="ascii").strip())
    except Exception:  # noqa: BLE001
        return "own Excel PID file unreadable"
    import subprocess
    chk = subprocess.run(["powershell", "-NoProfile", "-Command",
                          f"$p=Get-Process -Id {pid} -ErrorAction SilentlyContinue; if($p -and $p.ProcessName -eq 'EXCEL' -and "
                          f"$p.StartTime -ge [datetime]::FromFileTime({int((started - 5 + 11644473600) * 10**7)})){{Stop-Process -Id {pid} -Force; 'killed'}}"
                          f"elseif($p){{'not ours'}}else{{'gone'}}"], capture_output=True, text=True, timeout=60)
    out = (chk.stdout or "").strip()
    return f"own Excel PID {pid}: {out or 'unknown'}"


def _run_ps_hard_timeout(script: Path, env: dict, timeout: int, pid_file: Path | None = None, label: str = "") -> tuple[int | None, str]:
    """Run a PowerShell step with a REAL timeout (run_powershell only times out after the output ends). On timeout the
    PowerShell process we started is killed by PID, plus our own probe Excel (pid_file) - never the user's Excel."""
    import subprocess
    merged = os.environ.copy()
    merged.update({k: str(v) for k, v in env.items()})
    out_path = Path(str(script) + ".out.txt")
    started = time.time()
    log.info("Running %s (hard timeout %ss)", script, timeout)
    with open(out_path, "w", encoding="utf-8", errors="replace") as fh:
        proc = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                                env=merged, stdout=fh, stderr=subprocess.STDOUT)
        try:
            rc = proc.wait(timeout=timeout)
            note = ""
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                pass
            rc = None
            note = f"timed out after {timeout}s - stopped our PowerShell PID {proc.pid}; " + _kill_own_excel(pid_file, started)
    try:
        for line in out_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip():
                log.info("PS: %s", line.strip())
    except OSError:
        pass
    if rc is None:
        log.warning("%s %s", label or script.name, note)
    return rc, note


def _link_age_text(probe: dict) -> str:
    parts = []
    for s in probe.get("sources") or []:
        if s.get("ok"):
            parts.append(f"{s.get('file')} saved {s.get('lastSave')} ({s.get('ageHours')}h ago, {s.get('author')})")
        else:
            parts.append(f"{s.get('file')} NOT READABLE ({s.get('error')})")
    return "; ".join(parts)


def _links_wait_ready(cfg, opts) -> tuple[bool, str]:
    """Bounded READY wait after a links timeout: the normal READY gate script (read-only, never closes Excel) run under a
    hard timeout. Only our PowerShell is killed if a COM call blocks outright."""
    downloads = Path(opts["downloads"])
    wait = get_int(cfg, "links", "ready_wait_seconds", LINKS_READY_WAIT) if cfg is not None else LINKS_READY_WAIT
    env = dict(_ps_env(opts))
    env.update({"PC2_GATE_LABEL": "after links timeout", "PC2_READY_TIMEOUT_SECONDS": str(wait)})
    if os.environ.get("PC2_LINKS_OWN_EXCEL") == "1":
        return True, "test mode (own Excel on a copy) - no READY wait"
    rc, note = _run_ps_hard_timeout(_copy_script("wait_excel_ready.ps1", downloads), env, wait + 60, None,
                                    "LINKED LISTS READY wait")
    if rc == 0:
        return True, "Excel answered READY again"
    return False, note or f"Excel not READY after {wait}s (exit {rc})"


def refresh_links(cfg, opts) -> dict:
    """p- / Hold+Mod List <- Manager's OneDrive files. Probe (own Excel, hard timeout) -> UpdateLink in the workbook's Excel
    (hard timeout) -> verify counts / errors. NEVER raises: any failure = 'WARN LINKED LISTS NOT REFRESHED', old values kept."""
    global _LINKS_UPDATE_BLOCKED
    downloads = Path(opts["downloads"])
    probe: dict = {}
    warns: list[str] = []
    try:
        if os.environ.get("PC2_LINKS_FORCE_FAIL") == "probe":
            raise RuntimeError("TEST: forced link-source failure (PC2_LINKS_FORCE_FAIL=probe)")
        script = _copy_script("update_linked_lists_desktop.ps1", downloads)
        probe_path = downloads / "linked_lists_probe.json"
        pid_file = downloads / "linked_lists_probe.pid"
        summary = downloads / "linked_lists_update_summary.json"
        for f in (probe_path, pid_file, summary):
            try:
                f.unlink()
            except OSError:
                pass
        sources = os.environ.get("PC2_LINKS_SOURCES_OVERRIDE") or "|".join(LINK_SOURCES)
        env = dict(_ps_env(opts))
        env.update({"LINKS_PHASE": "probe", "LINKS_WORKDIR": str(downloads), "LINKS_PROBE": str(probe_path),
                    "LINKS_PID_FILE": str(pid_file), "LINKS_SOURCES": sources})
        if os.environ.get("PC2_LINKS_FORCE_HANG") == "probe":
            env["LINKS_FORCE_HANG"] = "probe"
        p_to = get_int(cfg, "links", "probe_timeout_seconds", LINKS_PROBE_TIMEOUT) if cfg is not None else LINKS_PROBE_TIMEOUT
        rc, note = _run_ps_hard_timeout(script, env, p_to, pid_file, "LINKED LISTS source check")
        if rc is None:
            raise RuntimeError(f"source check {note} - nothing updated")
        probe = _read_summary(probe_path)
        stale_h = get_int(cfg, "links", "stale_hours", LINKS_STALE_HOURS) if cfg is not None else LINKS_STALE_HOURS
        fast_s = get_int(cfg, "links", "fast_open_seconds", LINKS_FAST_OPEN_SECONDS) if cfg is not None else LINKS_FAST_OPEN_SECONDS
        for s in probe.get("sources") or []:
            if s.get("ok"):
                log.info("LINK SOURCE: %s last saved %s (%sh ago) by %s, %s rows", s.get("file"), s.get("lastSave"),
                         s.get("ageHours"), s.get("author"), s.get("rows"))
                if s.get("ageHours") is not None and float(s["ageHours"]) > stale_h:
                    w = f"{s.get('file')} was last saved {s.get('ageHours')}h ago ({s.get('lastSave')}) - older than {stale_h}h"
                    warns.append(w)
                    log.warning("WARN LINKED LIST SOURCE STALE: %s", w)
        if rc != 0 or not probe.get("ok"):
            bad = [f"{s.get('file')}: {s.get('error')}" for s in probe.get("sources") or [] if not s.get("ok")]
            raise RuntimeError("source check failed - nothing updated: " + ("; ".join(bad) or probe.get("error") or f"exit {rc}"))
        slow = [f"{s.get('file')} took {s.get('openSeconds')}s" for s in probe.get("sources") or []
                if s.get("openSeconds") is None or float(s["openSeconds"]) > fast_s]
        if slow:
            raise RuntimeError(f"source(s) slow to open (limit {fast_s}s) - UpdateLink not called, nothing updated: " + "; ".join(slow))
        if _LINKS_UPDATE_BLOCKED:
            raise RuntimeError(f"UpdateLink skipped - it timed out earlier in this run ({_LINKS_UPDATE_BLOCKED})")
        env.update({"LINKS_PHASE": "update", "LINKS_SUMMARY": str(summary)})
        env.pop("LINKS_PID_FILE", None)
        env.pop("LINKS_FORCE_HANG", None)
        if os.environ.get("PC2_LINKS_FORCE_HANG") == "update":
            env["LINKS_FORCE_HANG"] = "update"
        if os.environ.get("PC2_LINKS_OWN_EXCEL") == "1":  # tests on a COPY only
            env["LINKS_OWN_EXCEL"] = "1"
            env["LINKS_PID_FILE"] = str(pid_file)
        u_to = get_int(cfg, "links", "update_timeout_seconds", LINKS_UPDATE_TIMEOUT) if cfg is not None else LINKS_UPDATE_TIMEOUT
        rc, note = _run_ps_hard_timeout(script, env, u_to, pid_file if env.get("LINKS_OWN_EXCEL") else None,
                                        "LINKED LISTS update")
        if rc is None:
            _LINKS_UPDATE_BLOCKED = f"update {note}"
            ok, why = _links_wait_ready(cfg, opts)
            if ok:
                log.info("LINKED LISTS: after the update timeout - %s; the refresh continues", why)
            else:
                opts["_links_excel_busy"] = why
                log.warning("WARN LINKED LISTS: the workbook's Excel is still busy after the update timeout (%s) - it was NOT"
                            " closed; the whole-run retry takes over", why)
            raise RuntimeError(f"update {note} (the workbook's own Excel was NOT closed; "
                               f"{'Excel READY again' if ok else 'Excel still busy - handing to the whole-run retry'})")
        s = _read_summary(summary)
        if rc != 0 or not s.get("ok"):
            raise RuntimeError(f"update failed exit {rc}: {s.get('error') or 'see linked_lists_update_log.txt'}"
                               f" (updated so far: {len(s.get('updated') or [])})")
        b, a = s.get("before") or {}, s.get("after") or {}
        warns += list(s.get("warnings") or [])
        _log_sheet_done("p- / Hold+Mod List links", None,
                        f"{len(s.get('updated') or [])} source(s) updated; p- {b.get('p', {}).get('rows')} -> {a.get('p', {}).get('rows')} rows,"
                        f" Hold+Mod List {b.get('hm', {}).get('rows')} -> {a.get('hm', {}).get('rows')} rows, 0 error cells;"
                        f" sources say p- {probe.get('expectedP')}, Hold+Mod {probe.get('expectedHM')}")
        for w in s.get("warnings") or []:
            log.warning("WARN LINKED LISTS: %s", w)
        res = {"sheet": "p- / Hold+Mod List", "rows": a.get("hm", {}).get("rows"), "p_rows": a.get("p", {}).get("rows"),
               "ok": True, "sources": _link_age_text(probe)}
        if warns:
            res["warning"] = "LINKED LISTS: " + "; ".join(warns)
        return res
    except Exception as exc:  # noqa: BLE001
        ages = _link_age_text(probe) if probe else "source ages unknown"
        log.warning("WARN LINKED LISTS NOT REFRESHED - keeping the old p- / Hold+Mod List values; the refresh continues: %s"
                    " | sources: %s", exc, ages)
        opts["_links_warning"] = str(exc)
        return {"sheet": "p- / Hold+Mod List", "rows": None, "ok": True,
                "warning": f"LINKED LISTS NOT REFRESHED: {exc} | sources: {ages}" + (f" | {'; '.join(warns)}" if warns else "")}


# ------------------------------------------------------------------ privatecompany2 Cron dealer filter (2026-10-31)
def _dealer_env(opts, phase: str, downloads: Path, summary: Path) -> dict:
    env = dict(_ps_env(opts))
    env.update({"DEALER_PHASE": phase, "DEALER_WORKDIR": str(downloads), "DEALER_SUMMARY": str(summary),
                "DEALER_ALLOWED": "|".join(DEALER_ALLOWED), "DEALER_MAX_DROP": str(DEALER_MAX_DROP),
                "DEALER_ORIG": str(BOT_ROOT / "logs" / "privatecompany2_cron_A2_before_dealer_filter.txt")})
    if os.environ.get("PC2_DEALER_OWN_EXCEL") == "1":  # tests on a COPY only
        env["DEALER_OWN_EXCEL"] = "1"
        env["DEALER_PID_FILE"] = str(downloads / f"privatecompany2_dealer_{phase}.pid")
    if os.environ.get("PC2_DEALER_MAX_DROP"):
        env["DEALER_MAX_DROP"] = os.environ["PC2_DEALER_MAX_DROP"]
    if os.environ.get("PC2_DEALER_TEST_CALC") == "1":
        env["DEALER_TEST_CALC"] = "1"
    return env


def _dealer_run(script: Path, env: dict, label: str) -> tuple[int | None, str]:
    """Hard-timeout run. Test mode (own Excel on a copy) gets a longer limit + its own Excel PID file; production passes no
    PID file, so the workbook's own Excel is never killed."""
    own = env.get("DEALER_OWN_EXCEL") == "1"
    timeout = int(os.environ.get("PC2_DEALER_TIMEOUT") or (600 if own else DEALER_TIMEOUT))
    pid_file = Path(env["DEALER_PID_FILE"]) if own and env.get("DEALER_PID_FILE") else None
    if pid_file:
        try:
            pid_file.unlink()
        except OSError:
            pass
    return _run_ps_hard_timeout(script, env, timeout, pid_file, label)


def privatecompany2_dealer(cfg, opts) -> dict:
    """Wrap privatecompany2 Cron!A2 with the Store 2/3 dealer condition (once; idempotent). NEVER raises."""
    downloads = Path(opts["downloads"])
    try:
        if os.environ.get("PC2_DEALER_FORCE_FAIL") == "apply":
            raise RuntimeError("TEST: forced dealer-filter failure (PC2_DEALER_FORCE_FAIL=apply)")
        summary = downloads / "privatecompany2_dealer_apply_summary.json"
        try:
            summary.unlink()
        except OSError:
            pass
        script = _copy_script("privatecompany2_dealer_filter_desktop.ps1", downloads)
        rc, note = _dealer_run(script, _dealer_env(opts, "apply", downloads, summary), "PRIVATECOMPANY2 DEALER FILTER apply")
        s = _read_summary(summary)
        if rc is None or rc != 0 or not s.get("ok"):
            kept = "put back as it was" if s.get("restored") else "not changed"
            raise RuntimeError(f"{note or ('exit ' + str(rc))}: {s.get('error') or 'see privatecompany2_dealer_apply_log.txt'} (privatecompany2 Cron A2 {kept})")
        opts["_dealer_applied"] = bool(s.get("applied"))
        log.info("PRIVATECOMPANY2 DEALER FILTER %s on privatecompany2 Cron (BOB tab '%s'); dropped loans are logged after the recalculation",
                 "already in place" if s.get("already") else "APPLIED", s.get("bobSheet"))
        return {"step": "dealer", "ok": True, "applied": s.get("applied")}
    except Exception as exc:  # noqa: BLE001
        log.warning("WARN PRIVATECOMPANY2 DEALER FILTER NOT APPLIED - privatecompany2 Cron keeps its formula (the chain still rejects non-Store-2/3"
                    " dealers at export); the refresh continues: %s", exc)
        return {"step": "dealer", "ok": True, "warning": f"PRIVATECOMPANY2 DEALER FILTER NOT APPLIED: {exc}"}


def dealer_check(opts) -> None:
    """After CalculateFull, before the Cron fit: log the dropped loans + privatecompany2 Cron rows before/after; over DEALER_MAX_DROP
    the original formula is put back (read-only otherwise). NEVER raises."""
    downloads = Path(opts["downloads"])
    t0 = time.time()
    try:
        summary = downloads / "privatecompany2_dealer_check_summary.json"
        try:
            summary.unlink()
        except OSError:
            pass
        script = _copy_script("privatecompany2_dealer_filter_desktop.ps1", downloads)
        rc, note = _dealer_run(script, _dealer_env(opts, "check", downloads, summary), "PRIVATECOMPANY2 DEALER FILTER check")
        s = _read_summary(summary)
        if rc is None or rc != 0 or not s.get("ok"):
            raise RuntimeError(f"{note or ('exit ' + str(rc))}: {s.get('error') or 'see privatecompany2_dealer_check_log.txt'}")
        dropped = s.get("dropped") or []
        txt = "; ".join(f"{d.get('loan')} ({d.get('customer')}, dealer '{d.get('dealer')}', {d.get('status')})" for d in dropped)
        warn = None
        if s.get("reverted"):
            warn = (f"PRIVATECOMPANY2 DEALER FILTER REVERTED: it would drop {s.get('droppedCount')} loans (more than {int(os.environ.get('PC2_DEALER_MAX_DROP') or DEALER_MAX_DROP)}) -"
                    f" privatecompany2 Cron back to its original formula ({s.get('rowsAfter')} rows)")
            log.warning("WARN %s: %s", warn, txt)
        elif s.get("applied"):
            log.info("PRIVATECOMPANY2 DEALER FILTER: privatecompany2 Cron %s rows before -> %s after; dropped %s (dealer not Store 2/3): %s",
                     s.get("rowsBefore"), s.get("rowsAfter"), s.get("droppedCount"), txt or "none")
        for w in s.get("warnings") or []:
            if not s.get("reverted"):
                log.warning("WARN PRIVATECOMPANY2 DEALER FILTER: %s", w)
        _record(opts, "dealer_check", "ok", t0, rows=s.get("rowsAfter"), warning=warn,
                dropped=[d.get("loan") for d in dropped] or None)
    except Exception as exc:  # noqa: BLE001
        log.warning("WARN PRIVATECOMPANY2 DEALER CHECK FAILED (privatecompany2 Cron left as calculated; the chain still rejects non-Store-2/3"
                    " dealers at export): %s", exc)
        _record(opts, "dealer_check", "ok", t0, warning=f"PRIVATECOMPANY2 DEALER CHECK FAILED: {exc}")


def tag_column(opts, tag_step: str, mode: str) -> dict:
    """fill_tag_column.ps1 through Excel COM (manual calc during the fill, never Saves/closes). mode fill|check."""
    downloads = Path(opts["downloads"])
    t = TAGS[tag_step]
    summary = downloads / f"{tag_step}_{mode}_summary.json"
    try:
        summary.unlink()
    except OSError:
        pass
    env = _ps_env(opts)
    env.update({"TAG_SHEET_REGEX": t["sheet_regex"], "TAG_COL": t["col"], "TAG_VALUE": t["value"],
                "TAG_MODE": mode, "TAG_SUMMARY": str(summary), "TAG_HEADER": t.get("header", "")})
    rc = run_powershell(_copy_script("fill_tag_column.ps1", downloads), env=env)
    info = _read_json(summary)
    if rc != 0:
        raise RuntimeError(f"{t['label']}='{t['value']}' {mode} FAILED exit={rc}: {info.get('message') or 'see fill_tag_column_log.txt'}")
    log.info("TAG %s: %s %s = '%s' on %s rows", mode.upper(), info.get("sheet"), info.get("col") or t["col"], t["value"], info.get("rows"))
    return {"step": tag_step, "sheet": info.get("sheet"), "rows": info.get("rows"), "ok": True}


def tag_guard(opts) -> None:
    """Blocks the Save if any BOB/PrivateCompany3BOB data row is missing its tag (read-only check)."""
    for k in TAGS:
        tag_column(opts, k, "check")
    log.info("TAG GUARD OK: BOB 'PrivateCompany2' column (found by header) and PrivateCompany3BOB BT=PrivateCompany3 on every data row")


def sync_formulas(cfg, opts) -> dict:
    downloads = Path(opts["downloads"])
    script = _copy_script("sync_formulas_scoped.ps1", downloads)
    log.info("=== Refresh-sheet formula sync (six refresh sheets only; spill formulas never copied; no Save) ===")
    rc = run_powershell(script, env=_ps_env(opts))
    if rc != 0:
        raise RuntimeError(f"formula sync failed exit={rc}")
    log.info("FORMULA SYNC DONE")
    tag_guard(opts)  # no tag -> no Save
    return {"step": "formula_sync", "ok": True}


def _run_step(step: str, cfg, opts) -> dict:
    log.info("=== Starting %s ===", step)
    if step == "bob":
        return refresh_bob(cfg, opts)
    if step == "privatecompany3":
        return refresh_privatecompany3(cfg, opts)
    if step == "inception":
        return refresh_inception(cfg, opts)
    if step == "pc2trans":
        return refresh_pc2_trans(cfg, opts)
    if step == "privatecompany8":
        return refresh_privatecompany8(cfg, opts)
    if step == "ita":
        return refresh_ita(cfg, opts)
    if step == "schedule":
        return refresh_schedule(cfg, opts)
    if step == "privatecompany4":
        return refresh_privatecompany4(cfg, opts)
    if step == "tagged":
        return refresh_tagged(cfg, opts)
    if step == "links":
        return refresh_links(cfg, opts)
    if step == "dealer":
        return privatecompany2_dealer(cfg, opts)
    if step in TAGS:
        return tag_column(opts, step, "fill")
    if step == "sync":
        return sync_formulas(cfg, opts)
    if step == "final_save":
        return final_save(opts)
    raise ValueError(f"Unknown step {step}")


# ------------------------------------------------------------------ one attempt
def _record(opts, step: str, status: str, t0: float, **info) -> None:
    rec = {"step": step, "status": status, "seconds": round(time.time() - t0, 1)}
    rec.update({k: v for k, v in info.items() if v is not None})
    opts.setdefault("_steps", []).append(rec)


def _run_attempt(cfg, opts, mode: str, steps: list[str]) -> list[dict]:
    _export_gate_env(opts)
    results: list[dict] = []

    t0 = time.time()
    try:
        preflight(opts, "start of run")
        _record(opts, "preflight", "ok", t0)
    except Exception as exc:
        _record(opts, "preflight", "failed", t0, error=str(exc))
        raise

    if _downloads_enabled(cfg, opts) and (mode == "full") and get_bool(cfg, "browser", "predownload", True):
        log.info("=== Pre-download (before any Excel paste): PrivateCompany3, Master Saleslog, Finance Pmts, "
                 "PrivateCompany6 BOB, PC2 Trans, PC2 Schedule ===")
        t0 = time.time()
        try:
            predownload(cfg, opts)
            _record(opts, "downloads", "ok", t0, files={k: {"file": Path(v["file"]).name if v.get("file") else None,
                                                             "rows": v.get("rows")}
                                                         for k, v in opts.get("_fresh", {}).items()})
        except Exception as exc:
            _record(opts, "downloads", "failed", t0, error=str(exc))
            raise
        log.info("=== Pre-download OK ===")
        t0 = time.time()
        try:
            preflight(opts, "after downloads, before pasting")
            _record(opts, "preflight_before_paste", "ok", t0)
        except Exception as exc:
            _record(opts, "preflight_before_paste", "failed", t0, error=str(exc))
            raise

    if any(s != "final_save" for s in steps):
        t0 = time.time()
        prep_excel(opts)
        excel_gate(opts, "after Excel prep")
        _record(opts, "prep", "ok", t0)

    step_tries = max(1, get_int(cfg, "run", "step_tries", 3))
    step_wait = max(0, get_int(cfg, "run", "step_retry_wait_seconds", 30))
    for step in steps:
        t0 = time.time()
        tries = 1 if step == "final_save" else step_tries  # final Save has its own guarded save attempts
        res = None
        for tno in range(1, tries + 1):
            try:
                res = _run_step(step, cfg, opts)
                break
            except Exception as exc:
                if tno < tries and _step_retryable(exc):
                    log.warning("STEP RETRY: %s failed on try %s/%s (%s) - waiting %ss, then retrying ONLY this step "
                                "(the paste overwrites; nothing was saved)", step, tno, tries, exc, step_wait)
                    opts["_step_retries"] = opts.get("_step_retries", 0) + 1
                    _record(opts, step, "retry", t0, error=str(exc), try_no=tno)
                    time.sleep(step_wait)
                    try:
                        excel_gate(opts, f"before retry {tno + 1}/{tries} of {step}")
                    except Exception as gate_exc:  # noqa: BLE001
                        log.warning("Excel not ready before retry of %s: %s", step, gate_exc)
                    t0 = time.time()
                    continue
                if tries > 1:
                    log.error("STEP FAILED: %s failed %s/%s tries - this attempt fails", step, tno, tries)
                _record(opts, step, "failed", t0, error=str(exc), safety_copy=opts.get("_safety_copy"))
                raise
        if tries > 1 and tno > 1:
            log.info("STEP RETRY OK: %s passed on try %s/%s", step, tno, tries)
        results.append(res)
        _record(opts, step, "ok", t0, rows=res.get("rows"), stamp=res.get("stamp"),
                safety_copy=res.get("safety_copy"), save_seconds=res.get("save_seconds"), warning=res.get("warning"))
        log.info("=== Finished %s ===", step)
        if step == "links" and opts.get("_links_excel_busy"):
            raise LinksExcelBusyError(f"Excel still busy after the links step timed out ({opts['_links_excel_busy']}) - this"
                                      " attempt stops here, nothing was saved; Owner's Excel was NOT closed or restarted")
        if step != "final_save":
            step_pause(opts, f"after {step}")
            excel_gate(opts, f"after {step}")
    log.info(
        "Pipeline complete. Order was: %s. Mid-sheet Saves skipped; final Save only at end.",
        " -> ".join(steps),
    )
    return results


def _is_no_retry_auth_or_captcha(exc: BaseException) -> bool:
    if isinstance(exc, (bd.BlockedError, bd.LoginError)):
        return True
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, (bd.BlockedError, bd.LoginError)):
        return True
    import re as _re
    return bool(_re.search(r"(?i)(reCAPTCHA|captcha|login failed|privatecompany4_config|credentials incomplete)", str(exc)))


def _step_retryable(exc: BaseException) -> bool:
    """Retry just the failed step (Owner 2026-10-09: up to 3 tries) unless the workbook is in use by
    someone else, Excel crashed / a Save failed, or it is a login/captcha block (never loop)."""
    if isinstance(exc, (WorkbookInUseError, ExcelCrashedError, SaveStepError)):
        return False
    return not _is_no_retry_auth_or_captcha(exc)


def _retryable(exc: BaseException, opts) -> bool:
    """Whole-run retry only for failures BEFORE the final Save. Never after a crash during Save
    (safety copy written), never for a non-crash final-Save failure, never when the workbook is in use,
    and never on login/captcha errors."""
    if isinstance(exc, WorkbookInUseError):
        return False
    if isinstance(exc, ExcelCrashedError):
        return exc.exit_code != SAVE_RC_CRASH_DURING_SAVE
    if isinstance(exc, SaveStepError):
        return False
    if _is_no_retry_auth_or_captcha(exc):
        return False
    return True


def write_status(status: dict) -> None:
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATUS_FILE.write_text(json.dumps(status, indent=2, default=str), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not write %s: %s", STATUS_FILE, exc)


def summary_line(status: dict) -> str:
    parts = [f"RUN {status['result']}", f"mode={status.get('mode')}",
             f"attempts={status.get('attempts')}/{status.get('max_attempts')}"]
    last = (status.get("attempt_details") or [{}])[-1]
    for s in last.get("steps", []):
        tag = s["step"]
        if s.get("rows") is not None:
            tag += f"={s['rows']}"
        if s["status"] != "ok":
            tag += f"[{s['status'].upper()}]"
        parts.append(tag)
    for name, v in (last.get("sheets") or {}).items():
        parts.append(f"{name} {v.get('before_last_row')}->{v.get('after_last_row')}{'' if v.get('verified') else ' [UNVERIFIED]'}")
    for name, v in (last.get("cron") or {}).items():
        parts.append(f"{name} {v.get('before_last_row')}->{v.get('after_last_row')}/{v.get('mode', 'spill')} {v.get('spill_last_row')}"
                     f"{'' if v.get('verified') else ' [NOT VERIFIED]'}")
    if status.get("safety_copy"):
        parts.append(f"safety_copy={status['safety_copy']}")
    if status.get("save_seconds") is not None:
        parts.append(f"save={status['save_seconds']}s")
    if status.get("error"):
        parts.append(f"error={status['error']}")
    return " | ".join(parts)


def run_pipeline(
    mode: str | None = None,
    paste_only: bool | None = None,
    config_path: Path | None = None,
    headed: bool = False,
    scheduled: bool = False,
    skip_privatecompany3: bool = False,
) -> list[dict]:
    cfg = load_config(config_path)
    if headed:
        if not cfg.has_section("browser"):
            cfg.add_section("browser")
        cfg.set("browser", "headless", "false")
    privatecompany6.configure_retry(get_int(cfg, "privatecompany6", "retry_attempts", 6),
                             get_int(cfg, "privatecompany6", "retry_base_seconds", 10))
    overrides = {}
    if mode:
        overrides["mode"] = mode
    if paste_only is not None:
        overrides["paste_only"] = paste_only
    base_opts = as_run_options(cfg, overrides)
    base_opts["_privatecompany4_alert_state"] = {"sent": False}
    global _LINKS_UPDATE_BLOCKED
    _LINKS_UPDATE_BLOCKED = None
    mode = (base_opts["mode"] or "full").lower().strip()
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode}; choose from {MODES}")
    base_opts["_strict_privatecompany4"] = (mode == "privatecompany4")

    steps = select_steps(mode, scheduled, get_bool(cfg, "run", "ita_first_scheduled_pass_only", True))
    if skip_privatecompany3:
        if mode == "full":
            base_opts["skip_privatecompany3"] = True
            steps = [s for s in steps if s not in ("privatecompany3", "privatecompany3_tag")]
            log.warning("--skip-privatecompany3: the PrivateCompany3 download + PrivateCompany3BOB paste/tag steps are skipped this run "
                        "(PrivateCompany3BOB keeps today's earlier update; the tag guard still checks it before the Save)")
        else:
            log.warning("--skip-privatecompany3 is only used in full mode - ignored for mode %s", mode)
    log.info("Run type: %s | steps: %s", "SCHEDULED" if scheduled else "MANUAL", " -> ".join(steps))

    retries = int(base_opts.get("full_run_retries") or 0) if mode == "full" else 0
    wait = int(base_opts.get("full_run_retry_wait_seconds") or 180)
    max_attempts = 1 + max(0, retries)
    status = {
        "result": "FAIL", "mode": mode, "paste_only": bool(base_opts.get("paste_only")),
        "started": datetime.now().isoformat(timespec="seconds"), "max_attempts": max_attempts,
        "attempts": 0, "attempt_details": [], "safety_copy": None, "save_seconds": None, "error": None,
    }
    write_status(dict(status, result="RUNNING"))
    last_exc: BaseException | None = None
    try:
        for attempt in range(1, max_attempts + 1):
            opts = dict(base_opts)
            opts["_steps"] = []
            status["attempts"] = attempt
            log.info("=== ATTEMPT %s/%s (%s) ===", attempt, max_attempts, mode)
            t0 = time.time()
            try:
                results = _run_attempt(cfg, opts, mode, steps)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                status["attempt_details"].append({"attempt": attempt, "ok": False, "error": str(exc),
                                                  "seconds": round(time.time() - t0, 1), "steps": opts["_steps"],
                                                  "sheets": opts.get("_sheet_rows", {}), "cron": opts.get("_cron_rows", {})})
                status["safety_copy"] = opts.get("_safety_copy") or status["safety_copy"]
                status["error"] = str(exc)
                write_status(dict(status, result="RUNNING" if attempt < max_attempts else "FAIL"))
                if attempt < max_attempts and _retryable(exc, opts):
                    log.error("ATTEMPT %s/%s FAILED: %s", attempt, max_attempts, exc)
                    log.warning("Waiting %ss, then rerunning the full pipeline from the top "
                                "(ATTEMPT %s/%s; pastes overwrite, nothing was saved)", wait, attempt + 1, max_attempts)
                    time.sleep(wait)
                    continue
                if attempt < max_attempts:
                    log.error("ATTEMPT %s/%s FAILED and is not retryable (%s): %s",
                              attempt, max_attempts, type(exc).__name__, exc)
                raise
            fs = next((r for r in results if r.get("step") == "final_save"), {})
            status["attempt_details"].append({"attempt": attempt, "ok": True,
                                              "seconds": round(time.time() - t0, 1), "steps": opts["_steps"],
                                              "sheets": opts.get("_sheet_rows", {}), "cron": opts.get("_cron_rows", {})})
            status.update(result="PASS", error=None, safety_copy=fs.get("safety_copy"),
                          save_seconds=fs.get("save_seconds"))
            return results
        raise last_exc or RuntimeError("no attempt ran")  # pragma: no cover
    finally:
        status["finished"] = datetime.now().isoformat(timespec="seconds")
        write_status(status)
        line = summary_line(status)
        (log.info if status["result"] == "PASS" else log.error)(line)
