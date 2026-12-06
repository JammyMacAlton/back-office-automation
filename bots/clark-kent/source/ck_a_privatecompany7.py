"""CK-A-11 — PrivateCompany7 call recording index for Analysis Mode (read-only).

Once per Analysis run: log into PrivateCompany7, pull the report for the configured
campaign using a fixed max lookback window (14 days through today in
America/Chicago), and cache phones that have duration > 0. Recap calls
often predate EffectiveDate; the wide window catches those recordings.
Per-quote matching happens in ck_a_recording against CRM Phone1 on the contact page.
"""
from __future__ import annotations

import csv
import json
import logging
import os
import re
import time
from configparser import ConfigParser
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

PRIVATECOMPANY7_TZ = ZoneInfo("America/Chicago")
DEFAULT_CAMPAIGN_ID = "18178398592"
LOGIN_URL = "https://ycc.privatecompany7.example.com/#/login"
REPORT_URL_TEMPLATE = "https://ycc.privatecompany7.example.com/#/report-stats-report/{campaign_id}"
CACHE_FILENAME = "privatecompany7_recordings_cache.json"
RANGE_FILENAME = "privatecompany7_date_range.json"
LOCK_FILENAME = "privatecompany7_fetch.lock"
PRIVATECOMPANY7_FETCH_ATTEMPTS = 5
PRIVATECOMPANY7_MAX_RANGE_DAYS = 14
PRIVATECOMPANY7_GAP_SLACK_DAYS = 7
PRIVATECOMPANY7_REPORT_STABLE_POLLS = 4
PRIVATECOMPANY7_REPORT_POLL_SEC = 1.0
PRIVATECOMPANY7_REPORT_READY_TIMEOUT = 300.0
PRIVATECOMPANY7_RETRY_BACKOFF_SEC = (2, 5, 10, 15)
EFFECTIVE_DATE_KEYS = ("EffectiveDate", "effective_date", "Effective Date")
ENV_CACHE_PATH = "CK_A_PRIVATECOMPANY7_CACHE"
ENV_RUNS_DIR = "CK_A_RUNS_DIR"

_FILENAME_PHONE_RE = re.compile(r"_(\d{10,11})(?:-all\.mp3)?$", re.IGNORECASE)

# #region agent log
_DEBUG_LOG_PATH = Path(__file__).resolve().parents[1] / "debug-05c381.log"


def _agent_debug_log(
    hypothesis_id: str,
    location: str,
    message: str,
    data: dict[str, Any] | None = None,
    *,
    run_id: str = "pre-fix",
) -> None:
    """Append one NDJSON debug line (no secrets / PII)."""
    try:
        payload = {
            "sessionId": "05c381",
            "runId": run_id,
            "hypothesisId": hypothesis_id,
            "location": location,
            "message": message,
            "data": data or {},
            "timestamp": int(time.time() * 1000),
        }
        with _DEBUG_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, default=str) + "\n")
    except Exception:
        pass


# #endregion


def normalize_phone_key(raw: str) -> str:
    """Return 10-digit US key for matching CRM and PrivateCompany7 filenames."""
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    return digits


def parse_phone_from_filename(name: str) -> str:
    """Extract normalized phone key from a PrivateCompany7 recording filename."""
    text = str(name or "").strip()
    if not text:
        return ""
    match = _FILENAME_PHONE_RE.search(text.split("/")[-1])
    if match:
        return normalize_phone_key(match.group(1))
    parts = text.replace("-all.mp3", "").replace("-all.MP3", "").split("_")
    if parts:
        return normalize_phone_key(parts[-1])
    return ""


def parse_privatecompany7_table_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Build phone-keyed cache from parsed tbody rows (duration > 0 only)."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            duration = int(row.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        if duration <= 0:
            continue
        phone = parse_phone_from_filename(str(row.get("filename") or ""))
        if not phone:
            continue
        rec = {
            "duration": duration,
            "timestamp": str(row.get("timestamp") or "").strip(),
            "url": str(row.get("url") or "").strip(),
            "filename": str(row.get("filename") or "").strip(),
        }
        prev = out.get(phone)
        if not prev or duration > int(prev.get("duration") or 0):
            out[phone] = rec
    return out


def _today_report_date() -> str:
    return datetime.now(PRIVATECOMPANY7_TZ).strftime("%m/%d/%Y")


def _today_iso() -> str:
    return datetime.now(PRIVATECOMPANY7_TZ).date().isoformat()


def privatecompany7_max_lookback_range(
    when: datetime | None = None,
    *,
    range_days: int | None = None,
) -> tuple[str, str]:
    """Fixed PrivateCompany7 window: as far back as allowed through today (America/Chicago)."""
    today = (when or datetime.now(PRIVATECOMPANY7_TZ)).date()
    span = PRIVATECOMPANY7_MAX_RANGE_DAYS if range_days is None else range_days
    start = today - timedelta(days=span)
    return start.strftime("%m/%d/%Y"), today.strftime("%m/%d/%Y")


def _report_date_iso_prefix(report_date: str) -> str:
    """Convert MM/DD/YYYY to YYYY-MM-DD for Date/Time column matching."""
    text = (report_date or "").strip()
    if not text:
        return ""
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def _parse_effective_date_value(raw: str) -> date | None:
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in (
        "%m/%d/%Y",
        "%m/%d/%y",
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    # Excel/openpyxl often stringifies datetimes with a time suffix.
    token = re.split(r"[T\s]", text, maxsplit=1)[0]
    if token and token != text:
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
            try:
                return datetime.strptime(token, fmt).date()
            except ValueError:
                continue
    return None


def _row_effective_date_raw(row: dict[str, str]) -> str:
    for key in EFFECTIVE_DATE_KEYS:
        if key not in row:
            continue
        return str(row.get(key) or "").strip()
    return ""


def effective_date_range_from_rows(rows: list[dict[str, str]]) -> tuple[str, str]:
    """Return (start MM/DD/YYYY, end MM/DD/YYYY) from input EffectiveDate values."""
    dates: list[date] = []
    unparsed_samples: list[str] = []
    for row in rows:
        raw = _row_effective_date_raw(row)
        if not raw:
            continue
        parsed = _parse_effective_date_value(raw)
        if parsed:
            dates.append(parsed)
        elif len(unparsed_samples) < 3:
            unparsed_samples.append(raw)
    if not dates:
        if unparsed_samples:
            logger.error(
                "CK-A-11 EffectiveDate values present but none parsed — "
                "cannot derive PrivateCompany7 range (samples=%r)",
                unparsed_samples,
            )
        today = _today_report_date()
        return today, today
    start = min(dates)
    end = max(dates)
    return start.strftime("%m/%d/%Y"), end.strftime("%m/%d/%Y")


def _load_input_snapshot_rows(runs_dir: Path) -> list[dict[str, str]]:
    snap = runs_dir / "input_snapshot.csv"
    if not snap.is_file():
        return []
    try:
        with snap.open(encoding="utf-8-sig", newline="") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def _minmax_report_dates(*pairs: tuple[str, str]) -> tuple[str, str]:
    dates: list[date] = []
    for start, end in pairs:
        for raw in (start, end):
            parsed = _parse_effective_date_value(raw)
            if parsed:
                dates.append(parsed)
    if not dates:
        today = _today_report_date()
        return today, today
    return min(dates).strftime("%m/%d/%Y"), max(dates).strftime("%m/%d/%Y")


def seed_privatecompany7_report_range_from_rows(
    runs_dir: Path | str,
    rows: list[dict[str, str]] | None,
) -> tuple[str, str]:
    """Write max lookback range before PrivateCompany7 fetch (14 days through today)."""
    _ = rows  # EffectiveDate rows kept for API compat; range is not derived from them.
    runs_path = Path(runs_dir)
    start, end = privatecompany7_max_lookback_range()
    range_file = runs_path / RANGE_FILENAME
    try:
        range_file.write_text(
            json.dumps({"start": start, "end": end}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    return start, end


def resolve_privatecompany7_report_range(runs_dir: Path | str) -> tuple[str, str]:
    """Max lookback range; cached in privatecompany7_date_range.json when seeded."""
    runs_path = Path(runs_dir)
    range_file = runs_path / RANGE_FILENAME
    if range_file.is_file():
        try:
            data = json.loads(range_file.read_text(encoding="utf-8"))
            start = str(data.get("start") or "").strip()
            end = str(data.get("end") or "").strip()
            if start and end:
                return start, end
        except Exception:
            pass
    start, end = privatecompany7_max_lookback_range()
    try:
        range_file.write_text(
            json.dumps({"start": start, "end": end}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass
    return start, end


def _looks_like_report_timestamp(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    day = text.split()[0]
    return bool(_report_date_iso_prefix(day))


def _read_privatecompany7_date_fields(driver) -> dict[str, str]:
    data = driver.execute_script(
        """
        const start = document.querySelector("input[name='startDate']");
        const end = document.querySelector("input[name='endDate']");
        return {
          startDate: start ? (start.value || '').trim() : '',
          endDate: end ? (end.value || '').trim() : '',
        };
        """
    ) or {}
    return {
        "startDate": str(data.get("startDate") or "").strip(),
        "endDate": str(data.get("endDate") or "").strip(),
    }


def _set_privatecompany7_date_input(driver, name: str, value: str) -> None:
    """Set a date input by name. Re-query in JS so Angular re-renders cannot stale."""
    ok = driver.execute_script(
        """
        const el = document.querySelector('input[name="' + arguments[0] + '"]');
        if (!el) return false;
        el.scrollIntoView({block:'center'});
        el.focus();
        el.value = arguments[1];
        el.dispatchEvent(new Event('input', {bubbles:true}));
        el.dispatchEvent(new Event('change', {bubbles:true}));
        el.blur();
        return true;
        """,
        name,
        value,
    )
    if not ok:
        raise RuntimeError(f"PrivateCompany7 {name} field not found")
    time.sleep(0.2)


def _fill_privatecompany7_date_field_keys(driver, wait, name: str, value: str) -> None:
    """Type the date with a freshly found input — Angular often ignores JS value=."""
    from selenium.common.exceptions import StaleElementReferenceException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support import expected_conditions as EC

    last: Exception | None = None
    for _ in range(3):
        try:
            _wait_privatecompany7_dismissed(driver, timeout=10)
            el = wait.until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, f"input[name='{name}']"))
            )
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
            el.click()
            el.send_keys(Keys.CONTROL, "a")
            el.send_keys(Keys.DELETE)
            el.send_keys(value)
            el.send_keys(Keys.TAB)
            time.sleep(0.35)
            return
        except StaleElementReferenceException as exc:
            last = exc
            continue
    raise RuntimeError(f"PrivateCompany7 {name} field went stale") from last


def _set_privatecompany7_report_date_range(
    driver,
    wait,
    start_date: str,
    end_date: str,
) -> dict[str, str]:
    """Set start/end date fields; always keyboard-confirm so Angular binds them."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC

    _wait_privatecompany7_dismissed(driver)
    wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "input[name='startDate']")))
    # End first — PrivateCompany7 often copies today's date onto start when end is touched last.
    # JS value= alone is unreliable (Angular model can stay on today while DOM looks right).
    _set_privatecompany7_date_input(driver, "endDate", end_date)
    _wait_privatecompany7_dismissed(driver, timeout=15)
    _set_privatecompany7_date_input(driver, "startDate", start_date)
    _wait_privatecompany7_dismissed(driver, timeout=15)
    _fill_privatecompany7_date_field_keys(driver, wait, "endDate", end_date)
    _fill_privatecompany7_date_field_keys(driver, wait, "startDate", start_date)
    time.sleep(0.35)
    readback = _read_privatecompany7_date_fields(driver)

    if readback.get("startDate") != start_date or readback.get("endDate") != end_date:
        _fill_privatecompany7_date_field_keys(driver, wait, "endDate", end_date)
        _fill_privatecompany7_date_field_keys(driver, wait, "startDate", start_date)
        time.sleep(0.35)
        readback = _read_privatecompany7_date_fields(driver)

    if readback.get("startDate") != start_date or readback.get("endDate") != end_date:
        raise RuntimeError(
            f"PrivateCompany7 report dates not set — expected start={start_date!r} end={end_date!r}, "
            f"got startDate={readback.get('startDate')!r} endDate={readback.get('endDate')!r}"
        )
    logger.info(
        "PrivateCompany7 report dates set — startDate=%s endDate=%s",
        readback.get("startDate"),
        readback.get("endDate"),
    )
    return readback


def _set_privatecompany7_report_dates(driver, wait, date_value: str) -> dict[str, str]:
    """Single-day helper — sets start and end to the same date."""
    return _set_privatecompany7_report_date_range(driver, wait, date_value, date_value)


def _parse_timestamp_date(ts: str) -> date | None:
    text = str(ts or "").strip()
    if not text or not _looks_like_report_timestamp(text):
        return None
    day = text.split()[0]
    iso = _report_date_iso_prefix(day) or day
    try:
        return datetime.strptime(iso, "%Y-%m-%d").date()
    except ValueError:
        return None


def _min_max_ts_from_rows(rows: list[dict[str, Any]]) -> tuple[str, str]:
    stamps = [
        str(row.get("timestamp") or "").strip()
        for row in rows
        if _looks_like_report_timestamp(str(row.get("timestamp") or ""))
    ]
    if not stamps:
        return "", ""
    return min(stamps), max(stamps)


def gap_days_vs_report_start(min_ts: str, report_start: str) -> int | None:
    """Days earliest call is after report_start (0 = same day, positive = gap)."""
    call_day = _parse_timestamp_date(min_ts)
    start_text = str(report_start or "").strip()
    start_day = _parse_timestamp_date(start_text)
    if start_day is None and start_text:
        start_iso = _report_date_iso_prefix(start_text)
        if start_iso:
            try:
                start_day = datetime.strptime(start_iso, "%Y-%m-%d").date()
            except ValueError:
                start_day = None
    if call_day is None or start_day is None:
        return None
    return (call_day - start_day).days


def actual_span_days(min_ts: str, when: datetime | None = None) -> int | None:
    """Days from earliest call through today (America/Chicago)."""
    call_day = _parse_timestamp_date(min_ts)
    if call_day is None:
        return None
    today = (when or datetime.now(PRIVATECOMPANY7_TZ)).date()
    return (today - call_day).days


def _timestamp_days_from_rows(rows: list[dict[str, Any]]) -> list[str]:
    """Return sorted unique ISO-ish day prefixes from scrape row timestamps."""
    days: set[str] = set()
    for row in rows:
        ts = str(row.get("timestamp") or "").strip()
        if not ts or not _looks_like_report_timestamp(ts):
            continue
        day = ts.split()[0]
        day_iso = _report_date_iso_prefix(day) or day
        if day_iso:
            days.add(day_iso)
    return sorted(days)


def _phone_cache_day_stats(phones: dict[str, dict[str, Any]]) -> dict[str, Any]:
    days: set[str] = set()
    stamps: list[str] = []
    for rec in phones.values():
        if not isinstance(rec, dict):
            continue
        ts = str(rec.get("timestamp") or "").strip()
        if not ts:
            continue
        stamps.append(ts)
        day = ts.split()[0]
        day_iso = _report_date_iso_prefix(day) or day
        if day_iso:
            days.add(day_iso)
    return {
        "unique_day_count": len(days),
        "min_ts": min(stamps) if stamps else "",
        "max_ts": max(stamps) if stamps else "",
    }


def _validate_report_row_dates(
    rows: list[dict[str, Any]],
    report_start: str,
    report_end: str | None = None,
) -> None:
    """Fail if rows are outside range OR multi-day request got today-only / single-day data."""
    start_iso = _report_date_iso_prefix(report_start)
    end_iso = _report_date_iso_prefix(report_end or report_start)
    if not start_iso or not end_iso or not rows:
        return
    timestamps = [
        str(row.get("timestamp") or "").strip()
        for row in rows
        if str(row.get("timestamp") or "").strip()
    ]
    if not timestamps:
        return
    date_like = [ts for ts in timestamps if _looks_like_report_timestamp(ts)]
    if not date_like:
        raise RuntimeError(
            "PrivateCompany7 report scrape missed Date/Time column — "
            f"samples={timestamps[:3]}"
        )

    def _in_range(ts: str) -> bool:
        day = ts.split()[0] if ts else ""
        day_iso = _report_date_iso_prefix(day) or day
        return bool(day_iso and start_iso <= day_iso <= end_iso)

    matching = sum(1 for ts in date_like if _in_range(ts))
    today_iso = datetime.now(PRIVATECOMPANY7_TZ).strftime("%Y-%m-%d")
    unique_days = _timestamp_days_from_rows(rows)
    multi_day_request = start_iso < end_iso

    if matching == 0:
        sample = date_like[:3]
        hint = ""
        if sample and all(ts.split()[0].startswith(today_iso) for ts in sample):
            hint = " — Date/Time column shows today; date fields did not apply before Search"
        raise RuntimeError(
            f"PrivateCompany7 report returned wrong date: expected Date/Time between {start_iso} and {end_iso}, "
            f"samples={sample}{hint}"
        )

    # Multi-day window must not accept a today-only / single-day scrape as success.
    if multi_day_request:
        if len(unique_days) < 2:
            raise RuntimeError(
                f"PrivateCompany7 report returned too-narrow date coverage for range "
                f"{start_iso}–{end_iso}: unique_days={unique_days or date_like[:3]} "
                "(likely Search ran before dates applied, or table still showed today)"
            )
        if unique_days == [today_iso] and start_iso < today_iso:
            raise RuntimeError(
                f"PrivateCompany7 report returned today-only rows ({today_iso}) for multi-day range "
                f"{start_iso}–{end_iso} — date fields did not apply before Search"
            )


def _warn_coverage_gap(
    rows: list[dict[str, Any]],
    report_start: str,
    report_end: str | None = None,
) -> dict[str, Any]:
    """Log when earliest call is far after requested start (PrivateCompany7 retention ceiling)."""
    _ = report_end
    min_ts, _ = _min_max_ts_from_rows(rows)
    gap = gap_days_vs_report_start(min_ts, report_start) if min_ts else None
    span = actual_span_days(min_ts) if min_ts else None
    within_slack = gap is not None and gap <= PRIVATECOMPANY7_GAP_SLACK_DAYS
    if gap is not None and gap > PRIVATECOMPANY7_GAP_SLACK_DAYS:
        logger.warning(
            "PrivateCompany7 earliest call %s is %sd after requested start %s — actual_span=%sd",
            min_ts,
            gap,
            report_start,
            span if span is not None else "?",
        )
    return {
        "min_ts": min_ts,
        "gap_days_vs_requested_start": gap,
        "actual_span_days": span,
        "coverage_within_slack": within_slack,
    }


_SCRAPE_TABLE_JS = """
            function norm(s) {
              return (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            }
            const tables = Array.from(document.querySelectorAll('table'));
            let table = null;
            let map = {timestamp: 2, duration: 3, filename: 5, url: 6};
            for (const t of tables) {
              const headers = Array.from(t.querySelectorAll('thead th, tr th'))
                .map(th => norm(th.innerText || th.textContent));
              if (!headers.length) continue;
              const idx = {};
              headers.forEach((h, i) => {
                if (/date|time/.test(h) && idx.timestamp == null) idx.timestamp = i;
                if (/duration|length|sec/.test(h) && idx.duration == null) idx.duration = i;
                if (/file|recording|mp3/.test(h) && idx.filename == null) idx.filename = i;
              });
              if (idx.filename != null && idx.duration != null) {
                table = t;
                map = Object.assign(map, idx);
                break;
              }
            }
            if (!table) {
              table = tables.sort((a, b) =>
                b.querySelectorAll('tbody tr').length - a.querySelectorAll('tbody tr').length
              )[0];
            }
            const out = [];
            if (!table) return out;
            table.querySelectorAll('tbody tr').forEach(tr => {
              const tds = tr.querySelectorAll('td');
              if (tds.length < 4) return;
              const fileCell = tds[map.filename] || tds[tds.length - 2];
              const timeCell = tds[map.timestamp] || tds[2];
              const durCell = tds[map.duration] || tds[3];
              const link = fileCell ? fileCell.querySelector('a') : null;
              out.push({
                duration: durCell ? (durCell.innerText || '').trim() : '',
                timestamp: timeCell ? (timeCell.innerText || '').trim() : '',
                filename: fileCell ? (fileCell.innerText || '').trim() : '',
                url: link ? (link.getAttribute('href') || link.innerText || '').trim() : '',
              });
            });
            return out;
"""


def _scrape_privatecompany7_table_rows(driver) -> list[dict[str, Any]]:
    return list(driver.execute_script(_SCRAPE_TABLE_JS) or [])


def _scroll_privatecompany7_report_table(driver) -> None:
    """Scroll report table to bottom so lazy-loaded rows can render."""
    try:
        driver.execute_script(
            """
            const tbody = document.querySelector('table tbody');
            if (tbody) {
              tbody.scrollIntoView({block: 'end'});
              let parent = tbody.parentElement;
              while (parent) {
                if (parent.scrollHeight > parent.clientHeight + 4) {
                  parent.scrollTop = parent.scrollHeight;
                }
                parent = parent.parentElement;
              }
            }
            """
        )
    except Exception:
        pass


def _wait_privatecompany7_report_ready(
    driver,
    report_start: str,
    report_end: str,
    *,
    timeout: float = PRIVATECOMPANY7_REPORT_READY_TIMEOUT,
) -> dict[str, Any]:
    """Poll until row count and min_ts stabilize — do not scrape a partial table."""
    start_iso = _report_date_iso_prefix(report_start)
    end_iso = _report_date_iso_prefix(report_end)
    multi_day = bool(start_iso and end_iso and start_iso < end_iso)
    deadline = time.time() + timeout
    stable_rows = 0
    stable_min = 0
    last_row_count = -1
    last_min_ts: str | None = None
    last_rows: list[dict[str, Any]] = []

    def _build_result(*, load_stable: bool) -> dict[str, Any]:
        min_ts, max_ts = _min_max_ts_from_rows(last_rows)
        days = _timestamp_days_from_rows(last_rows)
        gap = gap_days_vs_report_start(min_ts, report_start) if min_ts else None
        span = actual_span_days(min_ts) if min_ts else None
        within_slack = gap is not None and gap <= PRIVATECOMPANY7_GAP_SLACK_DAYS
        return {
            "rows": last_rows,
            "row_count": len(last_rows),
            "min_ts": min_ts,
            "max_ts": max_ts,
            "unique_day_count": len(days),
            "gap_days_vs_requested_start": gap,
            "actual_span_days": span,
            "coverage_within_slack": within_slack,
            "load_stable": load_stable,
        }

    while time.time() < deadline:
        _scroll_privatecompany7_report_table(driver)
        _wait_privatecompany7_dismissed(driver, timeout=5.0)
        last_rows = _scrape_privatecompany7_table_rows(driver)
        min_ts, max_ts = _min_max_ts_from_rows(last_rows)
        row_count = len(last_rows)
        gap = gap_days_vs_report_start(min_ts, report_start) if min_ts else None
        span = actual_span_days(min_ts) if min_ts else None

        if row_count == last_row_count and row_count > 0:
            stable_rows += 1
        else:
            stable_rows = 1 if row_count > 0 else 0
        last_row_count = row_count

        if min_ts and min_ts == last_min_ts:
            stable_min += 1
        elif min_ts:
            stable_min = 1
            last_min_ts = min_ts
        else:
            stable_min = 0
            last_min_ts = None

        logger.info(
            "PrivateCompany7 poll rows=%s min_ts=%s gap_days=%s actual_span=%s "
            "stable_rows=%s/%s stable_min=%s/%s",
            row_count,
            min_ts or "",
            gap if gap is not None else "?",
            span if span is not None else "?",
            stable_rows,
            PRIVATECOMPANY7_REPORT_STABLE_POLLS,
            stable_min,
            PRIVATECOMPANY7_REPORT_STABLE_POLLS,
        )

        if not multi_day:
            if last_rows and stable_rows >= PRIVATECOMPANY7_REPORT_STABLE_POLLS:
                return _build_result(load_stable=True)
        else:
            fully_stable = (
                row_count > 0
                and stable_rows >= PRIVATECOMPANY7_REPORT_STABLE_POLLS
                and stable_min >= PRIVATECOMPANY7_REPORT_STABLE_POLLS
                and len(_timestamp_days_from_rows(last_rows)) >= 2
            )
            if fully_stable:
                if gap is not None and gap <= PRIVATECOMPANY7_GAP_SLACK_DAYS:
                    logger.info(
                        "PrivateCompany7 report ready — %s rows, min=%s max=%s gap_days=%s",
                        row_count,
                        min_ts,
                        max_ts,
                        gap,
                    )
                    return _build_result(load_stable=True)
                if time.time() + PRIVATECOMPANY7_REPORT_POLL_SEC >= deadline:
                    logger.warning(
                        "PrivateCompany7 report stable but earliest call %s is %sd after requested "
                        "start %s (actual_span=%sd) — accepting PrivateCompany7 retention ceiling",
                        min_ts,
                        gap if gap is not None else "?",
                        report_start,
                        span if span is not None else "?",
                    )
                    return _build_result(load_stable=True)

        time.sleep(PRIVATECOMPANY7_REPORT_POLL_SEC)

    if (
        last_rows
        and stable_rows >= PRIVATECOMPANY7_REPORT_STABLE_POLLS
        and stable_min >= PRIVATECOMPANY7_REPORT_STABLE_POLLS
        and (not multi_day or len(_timestamp_days_from_rows(last_rows)) >= 2)
    ):
        result = _build_result(load_stable=True)
        gap = result.get("gap_days_vs_requested_start")
        logger.warning(
            "PrivateCompany7 report stabilized at timeout — rows=%s min_ts=%s gap_days=%s",
            result.get("row_count"),
            result.get("min_ts"),
            gap if gap is not None else "?",
        )
        return result

    days = _timestamp_days_from_rows(last_rows)
    raise RuntimeError(
        f"PrivateCompany7 report did not stabilize within {timeout:.0f}s "
        f"(expected {start_iso}–{end_iso}, unique_days={days}, rows={len(last_rows)}, "
        f"stable_rows={stable_rows}, stable_min={stable_min})"
    )


def _wait_privatecompany7_report_span(
    driver,
    report_start: str,
    report_end: str,
    *,
    timeout: float = PRIVATECOMPANY7_REPORT_READY_TIMEOUT,
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper — returns rows only."""
    return list(
        _wait_privatecompany7_report_ready(
            driver, report_start, report_end, timeout=timeout
        ).get("rows")
        or []
    )


def _resolve_config_path(config_path: Path | str | None) -> Path:
    if config_path:
        return Path(config_path)
    from payment_core import resolve_config_path

    return resolve_config_path(None)


def _parse_privatecompany7config_text(text: str) -> dict[str, str]:
    """Parse privatecompany7config.txt; prefer first username/password pair whose username has @."""
    pairs: list[tuple[str, str]] = []
    pending_user = ""
    campaign_id = DEFAULT_CAMPAIGN_ID
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("http"):
            continue
        lower = line.lower()
        if lower.startswith("username:"):
            pending_user = line.split(":", 1)[1].strip()
        elif lower.startswith("password:"):
            password = line.split(":", 1)[1].strip()
            if pending_user and password:
                pairs.append((pending_user, password))
            pending_user = ""
        elif lower.startswith("campaign:") or lower.startswith("campaign_id:"):
            campaign_id = line.split(":", 1)[1].strip() or DEFAULT_CAMPAIGN_ID
    if not pairs:
        return {}
    chosen = next((p for p in pairs if "@" in p[0]), pairs[0])
    has_at = "@" in chosen[0]
    logger.info(
        "CK-A-11 privatecompany7config parse chose username shape has_at=%s (pairs=%s)",
        has_at,
        len(pairs),
    )
    return {
        "username": chosen[0],
        "password": chosen[1],
        "campaign_id": campaign_id or DEFAULT_CAMPAIGN_ID,
    }


def resolve_privatecompany7_config_path() -> Path | None:
    env = os.environ.get("PRIVATECOMPANY7_CONFIG", "").strip()
    if env:
        path = Path(env)
        return path if path.is_file() else None
    bot_root = Path(__file__).resolve().parent.parent
    seen: set[Path] = set()
    for directory in (bot_root, *bot_root.parents):
        if directory in seen:
            continue
        seen.add(directory)
        candidate = directory / "privatecompany7config.txt"
        if candidate.is_file():
            return candidate
    return None


def load_privatecompany7_settings(config_path: Path | str | None = None) -> dict[str, str]:
    dedicated = resolve_privatecompany7_config_path()
    if dedicated and dedicated.is_file():
        try:
            parsed = _parse_privatecompany7config_text(dedicated.read_text(encoding="utf-8", errors="replace"))
            if parsed:
                return parsed
        except OSError:
            pass

    path = _resolve_config_path(config_path)
    if not path.is_file():
        return {}
    try:
        from payment_core import _read_config_text

        text = _read_config_text(path)
    except Exception:
        return {}
    parser = ConfigParser()
    try:
        parser.read_string(text)
    except Exception:
        return {}
    if not parser.has_section("privatecompany7"):
        return {}
    username = parser.get("privatecompany7", "username", fallback="").strip()
    password = parser.get("privatecompany7", "password", fallback="").strip()
    campaign_id = parser.get("privatecompany7", "campaign_id", fallback=DEFAULT_CAMPAIGN_ID).strip()
    if not username or not password:
        return {}
    return {
        "username": username,
        "password": password,
        "campaign_id": campaign_id or DEFAULT_CAMPAIGN_ID,
    }


def cache_path_for_runs_dir(runs_dir: Path | str) -> Path:
    return Path(runs_dir) / CACHE_FILENAME


def privatecompany7_cache_succeeded(cache: dict[str, Any] | Path | str | None) -> bool:
    """True when PrivateCompany7 cache is a successful fetch suitable for SDIR Findings.

    Exhausted-error and skipped caches count as fresh (no more retries) but are
    NOT success ? Analysis Findings email must not send against those.
    """
    if cache is None:
        return False
    if isinstance(cache, (str, Path)):
        path = Path(cache)
        if not path.is_file():
            return False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(raw, dict):
            return False
        data = raw
    elif isinstance(cache, dict):
        data = cache
    else:
        return False
    if data.get("loaded") is False:
        return False
    if data.get("error"):
        return False
    if data.get("retries_exhausted"):
        return False
    if data.get("skipped"):
        return False
    if data.get("fetched_at"):
        return True
    phones = data.get("phones")
    if isinstance(phones, dict) and str(data.get("date") or "").strip():
        return True
    return False



def load_recording_cache(path: Path | str | None = None) -> dict[str, Any]:
    """Load cached PrivateCompany7 phones for today's run."""
    env_path = os.environ.get(ENV_CACHE_PATH, "").strip()
    if path is None and env_path:
        path = Path(env_path)
    if path is None:
        runs_dir = os.environ.get(ENV_RUNS_DIR, "").strip()
        if runs_dir:
            path = cache_path_for_runs_dir(runs_dir)
    if path is None:
        return {"date": "", "phones": {}}
    cache_file = Path(path)
    if not cache_file.is_file():
        return {"date": "", "phones": {}, "loaded": False}
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return {"date": "", "phones": {}, "loaded": False}
    if not isinstance(data, dict):
        return {"date": "", "phones": {}, "loaded": False}
    phones = data.get("phones") or {}
    if not isinstance(phones, dict):
        phones = {}
    return {
        "date": str(data.get("date") or ""),
        "campaign_id": str(data.get("campaign_id") or ""),
        "phones": phones,
        "error": data.get("error"),
        "skipped": data.get("skipped"),
        "loaded": True,
    }


def _cache_is_fresh(cache_file: Path) -> bool:
    """True only for a finished cache — success, skip, or retries already exhausted.

    An error cache without retries_exhausted is not fresh, so the next worker
    can try again. A poisoned today-only / single-day multi-range cache is never fresh.
    """
    if not cache_file.is_file():
        return False
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    if str(data.get("date") or "") != _today_iso():
        return False
    if data.get("skipped"):
        return True
    if data.get("error"):
        return bool(data.get("retries_exhausted"))
    if not (bool(data.get("fetched_at")) or "phones" in data):
        return False
    # Reject thin success caches written before multi-day validation existed.
    report_start = str(data.get("report_start") or "").strip()
    report_end = str(data.get("report_end") or "").strip()
    start_iso = _report_date_iso_prefix(report_start) if report_start else ""
    end_iso = _report_date_iso_prefix(report_end) if report_end else ""
    if start_iso and end_iso and start_iso < end_iso:
        day_count = data.get("unique_day_count")
        if day_count is None:
            phones = data.get("phones") if isinstance(data.get("phones"), dict) else {}
            day_count = int(_phone_cache_day_stats(phones).get("unique_day_count") or 0)
        try:
            day_count_int = int(day_count)
        except (TypeError, ValueError):
            day_count_int = 0
        if day_count_int < 2:
            logger.warning(
                "CK-A-11 rejecting thin PrivateCompany7 cache (unique_day_count=%s for %s–%s)",
                day_count_int,
                report_start,
                report_end,
            )
            return False
    if data.get("load_stable") is False:
        logger.warning("CK-A-11 rejecting unstable partial PrivateCompany7 cache")
        return False
    return True


def _write_cache(cache_file: Path, payload: dict[str, Any]) -> None:
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.environ[ENV_CACHE_PATH] = str(cache_file.resolve())


def _acquire_lock(lock_path: Path, timeout: float = 180.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with lock_path.open("x", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            return True
        except FileExistsError:
            time.sleep(0.5)
    return False


def _release_lock(lock_path: Path) -> None:
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


def _accept_privatecompany7_agreement(driver, wait) -> None:
    """Check the PrivateCompany7 login agreement (#agreement is a hidden checkbox)."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC

    try:
        box = wait.until(EC.presence_of_element_located((By.ID, "agreement")))
    except Exception:
        return

    if box.is_selected():
        return

    clicked = False
    for selector in ("label[for='agreement']", ".agreement label", "[data-testid='agreement']"):
        labels = driver.find_elements(By.CSS_SELECTOR, selector)
        if labels:
            driver.execute_script("arguments[0].click();", labels[0])
            clicked = True
            break

    if not clicked:
        driver.execute_script(
            "arguments[0].checked = true;"
            "arguments[0].dispatchEvent(new Event('input', {bubbles:true}));"
            "arguments[0].dispatchEvent(new Event('change', {bubbles:true}));"
            "arguments[0].click();",
            box,
        )

    time.sleep(0.2)
    if not box.is_selected():
        raise RuntimeError("PrivateCompany7 login agreement checkbox could not be checked")


def _wait_privatecompany7_dismissed(driver, timeout: float = 45.0) -> None:
    """Wait until PrivateCompany7's loading dimmer overlay is gone."""
    from selenium.webdriver.common.by import By

    deadline = time.time() + timeout
    while time.time() < deadline:
        dimmers = driver.find_elements(
            By.CSS_SELECTOR,
            ".ui.active.dimmer, .ui.active.transition.visible.inverted.dimmer",
        )
        if not any(d.is_displayed() for d in dimmers):
            return
        time.sleep(0.25)


def fetch_privatecompany7_recordings(
    username: str,
    password: str,
    *,
    campaign_id: str = DEFAULT_CAMPAIGN_ID,
    headless: bool = True,
    report_date: str | None = None,
    report_end_date: str | None = None,
    keep_open_seconds: float = 0,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Log into PrivateCompany7 and scrape the recording report for the requested date range."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    from payment_core import create_driver

    driver = create_driver(headless=headless)
    wait = WebDriverWait(driver, 45)
    try:
        driver.get(LOGIN_URL)
        pwd = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "input[type='password']")))
        user_candidates = driver.find_elements(
            By.CSS_SELECTOR,
            "input[type='email'], input[type='text'], input[name='username'], input[name='email']",
        )
        user_el = user_candidates[0] if user_candidates else None
        if user_el is None:
            raise RuntimeError("PrivateCompany7 login username field not found")
        user_el.clear()
        user_el.send_keys(username)
        pwd.clear()
        pwd.send_keys(password)
        _accept_privatecompany7_agreement(driver, wait)
        submit = None
        for selector in (
            "button[type='submit']",
            "#login-button",
            "button.primary",
            "button.ui.primary.button",
        ):
            found = driver.find_elements(By.CSS_SELECTOR, selector)
            if found:
                submit = found[0]
                break
        if submit is None:
            submit = driver.find_element(By.XPATH, "//button[contains(.,'Login') or contains(.,'Sign')]")
        submit.click()
        wait.until(lambda d: "#/login" not in (d.current_url or "").lower())

        report_url = REPORT_URL_TEMPLATE.format(campaign_id=campaign_id)
        driver.get(report_url)
        _wait_privatecompany7_dismissed(driver)
        start_date = (report_date or "").strip() or _today_report_date()
        end_date = (report_end_date or "").strip() or start_date
        # #region agent log
        _agent_debug_log(
            "A",
            "ck_a_privatecompany7.py:fetch_privatecompany7_recordings:before_set_dates",
            "Requested PrivateCompany7 report range",
            {"start_date": start_date, "end_date": end_date, "headless": headless},
        )
        # #endregion
        date_readback = _set_privatecompany7_report_date_range(driver, wait, start_date, end_date)
        logger.info(
            "PrivateCompany7 date fields before Search: start=%s end=%s",
            date_readback.get("startDate"),
            date_readback.get("endDate"),
        )
        # #region agent log
        ng_before = driver.execute_script(
            """
            const start = document.querySelector("input[name='startDate']");
            const end = document.querySelector("input[name='endDate']");
            function ngVal(el) {
              if (!el) return null;
              try {
                if (el.__ngContext__) return 'has_ngContext';
              } catch (e) {}
              return {
                value: (el.value || '').trim(),
                defaultValue: (el.defaultValue || '').trim(),
                getAttribute: (el.getAttribute('value') || '').trim(),
              };
            }
            return { start: ngVal(start), end: ngVal(end), url: location.href };
            """
        )
        _agent_debug_log(
            "A",
            "ck_a_privatecompany7.py:fetch_privatecompany7_recordings:before_search",
            "Date field readback before Search",
            {
                "expected_start": start_date,
                "expected_end": end_date,
                "readback": date_readback,
                "input_probe": ng_before,
            },
        )
        # #endregion
        _wait_privatecompany7_dismissed(driver)
        search = wait.until(EC.presence_of_element_located((By.ID, "generate-report-button")))
        try:
            wait.until(EC.element_to_be_clickable((By.ID, "generate-report-button")))
            search.click()
        except Exception:
            driver.execute_script("arguments[0].click();", search)
        _wait_privatecompany7_dismissed(driver)
        wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, "table tbody tr td")) >= 4)
        ready = _wait_privatecompany7_report_ready(
            driver, start_date, end_date, timeout=PRIVATECOMPANY7_REPORT_READY_TIMEOUT
        )
        parsed = list(ready.get("rows") or [])
        # #region agent log
        after_search = driver.execute_script(
            """
            const start = document.querySelector("input[name='startDate']");
            const end = document.querySelector("input[name='endDate']");
            const pagers = Array.from(document.querySelectorAll(
              '.pagination, .pager, [class*=\"pagination\"], button, a'
            )).map(el => (el.innerText || '').trim()).filter(Boolean).slice(0, 40);
            const rowCount = document.querySelectorAll('table tbody tr').length;
            return {
              startDate: start ? (start.value || '').trim() : '',
              endDate: end ? (end.value || '').trim() : '',
              rowCount: rowCount,
              pagerHints: pagers.filter(t => /page|next|prev|\\d+\\s*of\\s*\\d+|showing/i.test(t)).slice(0, 15),
            };
            """
        )
        _agent_debug_log(
            "C",
            "ck_a_privatecompany7.py:fetch_privatecompany7_recordings:after_search",
            "Date fields + pager hints after Search",
            {
                "expected_start": start_date,
                "expected_end": end_date,
                "after_search": after_search,
            },
        )
        ts_list = [
            str(row.get("timestamp") or "").strip()
            for row in list(parsed)
            if str(row.get("timestamp") or "").strip()
        ]
        day_counts: dict[str, int] = {}
        for ts in ts_list:
            day = ts.split()[0] if ts else ""
            if day:
                day_counts[day] = day_counts.get(day, 0) + 1
        unique_days = sorted(day_counts.keys())
        today_iso = datetime.now(PRIVATECOMPANY7_TZ).strftime("%Y-%m-%d")
        _agent_debug_log(
            "D",
            "ck_a_privatecompany7.py:fetch_privatecompany7_recordings:parsed_rows",
            "Scraped report row date coverage",
            {
                "expected_start": start_date,
                "expected_end": end_date,
                "row_count": len(list(parsed)),
                "unique_day_count": len(unique_days),
                "unique_days_sample": unique_days[:8] + (unique_days[-3:] if len(unique_days) > 8 else []),
                "min_ts": min(ts_list) if ts_list else "",
                "max_ts": max(ts_list) if ts_list else "",
                "today_only": bool(unique_days) and unique_days == [today_iso],
                "today_iso": today_iso,
                "day_counts_head": {k: day_counts[k] for k in unique_days[:5]},
            },
        )
        # #endregion
        _validate_report_row_dates(list(parsed), start_date, end_date)
        coverage = _warn_coverage_gap(list(parsed), start_date, end_date)
        fetch_meta = {
            "min_ts": ready.get("min_ts") or coverage.get("min_ts") or "",
            "max_ts": ready.get("max_ts") or "",
            "unique_day_count": ready.get("unique_day_count"),
            "gap_days_vs_requested_start": ready.get("gap_days_vs_requested_start"),
            "actual_span_days": ready.get("actual_span_days"),
            "coverage_within_slack": ready.get("coverage_within_slack"),
            "load_stable": ready.get("load_stable"),
        }
        sample_ts = [
            str(row.get("timestamp") or "").strip()
            for row in parsed[:3]
            if str(row.get("timestamp") or "").strip()
        ]
        if sample_ts:
            logger.info("PrivateCompany7 Date/Time samples: %s", sample_ts)
        phones = parse_privatecompany7_table_rows(list(parsed))
        # #region agent log
        phone_days: dict[str, int] = {}
        for rec in phones.values():
            ts = str(rec.get("timestamp") or "").strip()
            day = ts.split()[0] if ts else ""
            if day:
                phone_days[day] = phone_days.get(day, 0) + 1
        _agent_debug_log(
            "B",
            "ck_a_privatecompany7.py:fetch_privatecompany7_recordings:cache_built",
            "Phone cache built from scraped rows",
            {
                "phone_count": len(phones),
                "phone_unique_days": len(phone_days),
                "phone_day_counts": dict(sorted(phone_days.items())[:10]),
            },
        )
        # #endregion
        if keep_open_seconds > 0:
            logger.info("Keeping PrivateCompany7 browser open for %.0fs — watch the report table", keep_open_seconds)
            time.sleep(keep_open_seconds)
        return phones, fetch_meta
    finally:
        try:
            driver.quit()
        except Exception:
            pass


def _attach_privatecompany7_run_log(runs_path: Path) -> logging.Handler | None:
    """Write CK-A-11 / PrivateCompany7 logger lines into the run folder (visible without debug dump)."""
    try:
        runs_path.mkdir(parents=True, exist_ok=True)
        log_path = runs_path / "privatecompany7_fetch.log"
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setLevel(logging.INFO)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        logger.addHandler(handler)
        return handler
    except OSError as exc:
        logger.warning("CK-A-11 could not open privatecompany7_fetch.log: %s", exc)
        return None


def ensure_privatecompany7_recording_cache(
    runs_dir: Path | str,
    config_path: Path | str | None,
    *,
    headless: bool = True,
    worker_id: int = 0,
    force: bool = False,
) -> Path | None:
    """Fetch PrivateCompany7 cache once per run (file-locked). Returns cache path or None.

    force=True skips the fresh-cache short-circuit so finish-time recovery can
    refetch after an exhausted-error / skipped prefetch.
    """
    runs_path = Path(runs_dir)
    cache_file = cache_path_for_runs_dir(runs_path)
    lock_file = runs_path / LOCK_FILENAME
    os.environ[ENV_RUNS_DIR] = str(runs_path.resolve())
    privatecompany7_handler = _attach_privatecompany7_run_log(runs_path)

    try:
        if not force and _cache_is_fresh(cache_file):
            os.environ[ENV_CACHE_PATH] = str(cache_file.resolve())
            return cache_file

        settings = load_privatecompany7_settings(config_path)
        if not settings:
            logger.warning(
                "CK-A-11 PrivateCompany7 cache skipped — add privatecompany7config.txt at hub root or [privatecompany7] in Config.txt"
            )
            _write_cache(
                cache_file,
                {
                    "date": _today_iso(),
                    "campaign_id": DEFAULT_CAMPAIGN_ID,
                    "phones": {},
                    "skipped": "privatecompany7_not_configured",
                },
            )
            return cache_file

        got_lock = _acquire_lock(lock_file, timeout=180.0)
        if not got_lock:
            deadline = time.time() + 180.0
            while time.time() < deadline:
                if _cache_is_fresh(cache_file):
                    os.environ[ENV_CACHE_PATH] = str(cache_file.resolve())
                    return cache_file
                time.sleep(0.5)
            logger.warning("CK-A-11 PrivateCompany7 cache wait timed out (worker %s)", worker_id)
            return cache_file if cache_file.is_file() else None

        try:
            if not force and _cache_is_fresh(cache_file):
                os.environ[ENV_CACHE_PATH] = str(cache_file.resolve())
                return cache_file
            report_start, report_end = resolve_privatecompany7_report_range(runs_path)
            logger.info(
                "CK-A-11 fetching PrivateCompany7 recordings (worker %s) range %s – %s",
                worker_id,
                report_start,
                report_end,
            )
            last_exc: Exception | None = None
            phones: dict[str, dict[str, Any]] | None = None
            fetch_meta: dict[str, Any] = {}
            for attempt in range(1, PRIVATECOMPANY7_FETCH_ATTEMPTS + 1):
                try:
                    # PrivateCompany7's report SPA does not scrape reliably in headless Chrome.
                    # Analysis CRM workers stay headless; this one window is headed.
                    phones, fetch_meta = fetch_privatecompany7_recordings(
                        settings["username"],
                        settings["password"],
                        campaign_id=settings.get("campaign_id") or DEFAULT_CAMPAIGN_ID,
                        headless=False,
                        report_date=report_start,
                        report_end_date=report_end,
                    )
                    last_exc = None
                    break
                except Exception as exc:  # noqa: BLE001 — retry then degrade
                    last_exc = exc
                    detail = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
                    logger.warning(
                        "CK-A-11 PrivateCompany7 fetch attempt %s/%s failed (%s)%s",
                        attempt,
                        PRIVATECOMPANY7_FETCH_ATTEMPTS,
                        type(exc).__name__,
                        f" — {detail}" if detail else "",
                    )
                    if attempt < PRIVATECOMPANY7_FETCH_ATTEMPTS:
                        backoff_idx = min(attempt - 1, len(PRIVATECOMPANY7_RETRY_BACKOFF_SEC) - 1)
                        sleep_sec = PRIVATECOMPANY7_RETRY_BACKOFF_SEC[backoff_idx]
                        logger.info(
                            "CK-A-11 PrivateCompany7 fetch backing off %.0fs before attempt %s",
                            sleep_sec,
                            attempt + 1,
                        )
                        time.sleep(sleep_sec)
            if phones is not None and last_exc is None:
                day_stats = _phone_cache_day_stats(phones)
                payload = {
                    "date": _today_iso(),
                    "report_start": report_start,
                    "report_end": report_end,
                    "campaign_id": settings.get("campaign_id") or DEFAULT_CAMPAIGN_ID,
                    "phones": phones,
                    "fetched_at": datetime.now(PRIVATECOMPANY7_TZ).isoformat(),
                    "unique_day_count": day_stats["unique_day_count"],
                    "min_ts": day_stats["min_ts"],
                    "max_ts": day_stats["max_ts"],
                    "gap_days_vs_requested_start": fetch_meta.get(
                        "gap_days_vs_requested_start"
                    ),
                    "actual_span_days": fetch_meta.get("actual_span_days"),
                    "coverage_within_slack": fetch_meta.get("coverage_within_slack"),
                    "load_stable": fetch_meta.get("load_stable"),
                }
                _write_cache(cache_file, payload)
                logger.info(
                    "CK-A-11 PrivateCompany7 cache ready — %s phone(s), %s unique day(s) %s…%s "
                    "(gap_days=%s actual_span=%s)",
                    len(phones),
                    day_stats["unique_day_count"],
                    day_stats["min_ts"],
                    day_stats["max_ts"],
                    fetch_meta.get("gap_days_vs_requested_start"),
                    fetch_meta.get("actual_span_days"),
                )
                return cache_file
            logger.warning(
                "CK-A-11 PrivateCompany7 fetch failed after %s attempts (%s) — recording checks will be Unknown",
                PRIVATECOMPANY7_FETCH_ATTEMPTS,
                type(last_exc).__name__ if last_exc else "unknown",
            )
            _write_cache(
                cache_file,
                {
                    "date": _today_iso(),
                    "report_start": report_start,
                    "report_end": report_end,
                    "campaign_id": settings.get("campaign_id") or DEFAULT_CAMPAIGN_ID,
                    "phones": {},
                    "error": type(last_exc).__name__ if last_exc else "PrivateCompany7 fetch failed",
                    "retries_exhausted": True,
                    "unique_day_count": 0,
                },
            )
            return cache_file
        finally:
            _release_lock(lock_file)
    finally:
        if privatecompany7_handler is not None:
            logger.removeHandler(privatecompany7_handler)
            try:
                privatecompany7_handler.close()
            except Exception:
                pass


def run_headed_privatecompany7_recover(
    runs_path: Path | str,
    config_path: Path | str | None = None,
) -> bool:
    """Second-chance headed 14-day PrivateCompany7 ensure+cache write (no COMPLETE edit).

    Used when finish-path force ensure still leaves a non-success cache.
    Returns True only when the written cache passes privatecompany7_cache_succeeded.
    """
    runs_dir = Path(runs_path)
    cache_file = cache_path_for_runs_dir(runs_dir)
    os.environ[ENV_RUNS_DIR] = str(runs_dir.resolve())
    privatecompany7_handler = _attach_privatecompany7_run_log(runs_dir)
    try:
        settings = load_privatecompany7_settings(config_path)
        if not settings:
            logger.warning(
                "CK-A-11 headed recover skipped — PrivateCompany7 not configured"
            )
            _write_cache(
                cache_file,
                {
                    "date": _today_iso(),
                    "campaign_id": DEFAULT_CAMPAIGN_ID,
                    "phones": {},
                    "skipped": "privatecompany7_not_configured",
                    "recover": True,
                },
            )
            return False

        report_start, report_end = privatecompany7_max_lookback_range()
        logger.info(
            "CK-A-11 headed recover fetching PrivateCompany7 range %s – %s (attempts=%s)",
            report_start,
            report_end,
            PRIVATECOMPANY7_FETCH_ATTEMPTS,
        )
        last_exc: Exception | None = None
        phones: dict[str, dict[str, Any]] | None = None
        fetch_meta: dict[str, Any] = {}
        for attempt in range(1, PRIVATECOMPANY7_FETCH_ATTEMPTS + 1):
            try:
                phones, fetch_meta = fetch_privatecompany7_recordings(
                    settings["username"],
                    settings["password"],
                    campaign_id=settings.get("campaign_id") or DEFAULT_CAMPAIGN_ID,
                    headless=False,
                    report_date=report_start,
                    report_end_date=report_end,
                )
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                detail = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
                logger.warning(
                    "CK-A-11 headed recover attempt %s/%s failed (%s)%s",
                    attempt,
                    PRIVATECOMPANY7_FETCH_ATTEMPTS,
                    type(exc).__name__,
                    f" — {detail}" if detail else "",
                )
                if attempt < PRIVATECOMPANY7_FETCH_ATTEMPTS:
                    backoff_idx = min(attempt - 1, len(PRIVATECOMPANY7_RETRY_BACKOFF_SEC) - 1)
                    sleep_sec = PRIVATECOMPANY7_RETRY_BACKOFF_SEC[backoff_idx]
                    logger.info(
                        "CK-A-11 headed recover backing off %.0fs before attempt %s",
                        sleep_sec,
                        attempt + 1,
                    )
                    time.sleep(sleep_sec)

        if phones is not None and last_exc is None:
            day_stats = _phone_cache_day_stats(phones)
            payload = {
                "date": _today_iso(),
                "report_start": report_start,
                "report_end": report_end,
                "campaign_id": settings.get("campaign_id") or DEFAULT_CAMPAIGN_ID,
                "phones": phones,
                "fetched_at": datetime.now(PRIVATECOMPANY7_TZ).isoformat(),
                "unique_day_count": day_stats["unique_day_count"],
                "min_ts": day_stats["min_ts"],
                "max_ts": day_stats["max_ts"],
                "gap_days_vs_requested_start": fetch_meta.get(
                    "gap_days_vs_requested_start"
                ),
                "actual_span_days": fetch_meta.get("actual_span_days"),
                "coverage_within_slack": fetch_meta.get("coverage_within_slack"),
                "load_stable": fetch_meta.get("load_stable"),
                "recover": True,
            }
            _write_cache(cache_file, payload)
            logger.info(
                "CK-A-11 headed recover cache ready — %s phone(s), %s unique day(s)",
                len(phones),
                day_stats["unique_day_count"],
            )
            os.environ[ENV_CACHE_PATH] = str(cache_file.resolve())
            return privatecompany7_cache_succeeded(cache_file)

        logger.warning(
            "CK-A-11 headed recover failed after %s attempts (%s)",
            PRIVATECOMPANY7_FETCH_ATTEMPTS,
            type(last_exc).__name__ if last_exc else "unknown",
        )
        _write_cache(
            cache_file,
            {
                "date": _today_iso(),
                "report_start": report_start,
                "report_end": report_end,
                "campaign_id": settings.get("campaign_id") or DEFAULT_CAMPAIGN_ID,
                "phones": {},
                "error": type(last_exc).__name__ if last_exc else "PrivateCompany7 recover failed",
                "retries_exhausted": True,
                "unique_day_count": 0,
                "recover": True,
            },
        )
        return False
    finally:
        if privatecompany7_handler is not None:
            logger.removeHandler(privatecompany7_handler)
            try:
                privatecompany7_handler.close()
            except Exception:
                pass
