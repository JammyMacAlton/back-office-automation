"""CK-10 Run_ScrapeHistory — read-only History tab note scrape with single CSV export."""
from __future__ import annotations

import csv
import logging
import os
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from command_center.csv_write import CSV_OUTPUT_ENCODING

logger = logging.getLogger(__name__)

# Telerik RadGrid: data rows live in rgMasterTable (..._ctl00), not GridData wrapper alone.
HISTORY_GRID_TABLE_ID = (
    "ctl00_ContentPlaceHolder1_DetailsFormView_rgHistory_rgHistory_ctl00"
)
HISTORY_GRID_READY_CSS = (
    'table[id*="rgHistory_rgHistory"][id*="_ctl00"], '
    'table.rgMasterTable[id*="rgHistory"]'
)
HISTORY_NOTES_SUBDIR = "history_notes"
MAX_HISTORY_PAGES = 500

NOTES_CSV_HEADERS = (
    "QuoteId",
    "PolicyId",
    "HistoryId",
    "NoteSeq",
    "NoteDate",
    "Author",
    "NoteType",
    "NoteBody",
    "ScrapedAt",
)

MANIFEST_CSV_HEADERS = (
    "QuoteId",
    "Status",
    "NoteCount",
    "ErrorMessage",
    "ScrapedAt",
    "WorkerId",
)

NOTES_EXPORT_SUFFIX = "_NOTES.csv"
MANIFEST_EXPORT_SUFFIX = "_NOTES_MANIFEST.csv"

# PrivateCompany1 History dates look like "8/26/2026 2:31 PM". Compare calendar days only.
_NOTE_DATE_PREFIX = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})")
_NOTE_SINCE_ISO_FORMATS = ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")


def parse_history_note_date(raw: str | None) -> date | None:
    """Calendar date from a History grid NoteDate, or None if unparseable."""
    text = re.sub(r"\s+", " ", str(raw or "").replace("\u00a0", " ")).strip()
    if not text:
        return None
    match = _NOTE_DATE_PREFIX.match(text)
    if match:
        month, day, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if year < 100:
            year += 2000
        try:
            return date(year, month, day)
        except ValueError:
            return None
    for fmt in _NOTE_SINCE_ISO_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_notes_since(raw: str | date | datetime | None) -> date | None:
    """Cutoff date from the drawer picker (YYYY-MM-DD) or a History-style date."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    for fmt in _NOTE_SINCE_ISO_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return parse_history_note_date(text)


def filter_notes_by_since(
    notes: list[dict[str, Any]],
    cutoff: date,
) -> tuple[list[dict[str, Any]], bool]:
    """Keep notes on/after cutoff.

    History is newest-first. ``stop_paging`` is True once an older note appears
    and no newer note follows it on the same page — later pages are older.
    Unparseable dates are kept so we do not drop unknown rows.
    """
    kept: list[dict[str, Any]] = []
    saw_older = False
    saw_newer_after_older = False
    for raw in notes:
        note_day = parse_history_note_date(
            str(raw.get("noteDate") or raw.get("NoteDate") or "")
        )
        if note_day is None:
            kept.append(raw)
            continue
        if note_day >= cutoff:
            kept.append(raw)
            if saw_older:
                saw_newer_after_older = True
        else:
            saw_older = True
    return kept, saw_older and not saw_newer_after_older


_HEADER_FIELD_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("date", "created", "created date", "note date", "when"), "NoteDate"),
    (("user", "created by", "author", "agent", "by"), "Author"),
    (("type", "note type", "category"), "NoteType"),
    (("subject", "title"), "NoteSubject"),
    (("note", "description", "comments", "comment", "text", "body"), "NoteBody"),
)

SCRAPE_GRID_JS = """
function normLine(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/[ \\t]+/g, ' ').trim();
}
function normBlock(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\r\\n/g, '\\n').trim();
}
function historyIdFromRow(row) {
  const html = row.innerHTML || '';
  const m = html.match(/OpenEditHistory\\((\\d+)/i) || html.match(/DeleteHistory\\((\\d+)/i);
  return m ? m[1] : '';
}
function readHistoryRow(row) {
  const cells = [...row.cells];
  if (cells.length < 4) return null;
  const dateEl = row.querySelector('[id*="lblHistoryCreateDate"]');
  const authorSpan = cells[1] ? cells[1].querySelector('span[title]') : null;
  const noteDate = normLine(dateEl ? dateEl.innerText : cells[0].innerText);
  const authorLogin = authorSpan ? normLine(authorSpan.getAttribute('title') || '') : '';
  const author = normLine(authorSpan ? authorSpan.innerText : cells[1].innerText);
  const noteType = normLine(cells[2].innerText || cells[2].textContent);
  const noteBody = normBlock(cells[3].innerText || cells[3].textContent);
  if (!noteDate && !author && !noteType && !noteBody) return null;
  return {
    historyId: historyIdFromRow(row),
    noteDate,
    author,
    authorLogin,
    noteType,
    noteBody,
  };
}
const table = document.getElementById(arguments[0])
  || document.querySelector('table[id*="rgHistory_rgHistory"][id*="_ctl00"]')
  || document.querySelector('table.rgMasterTable[id*="rgHistory"]');
if (!table) {
  return { ok: false, error: 'History rgMasterTable not found', notes: [] };
}
const notes = [];
for (const row of table.querySelectorAll('tbody tr.rgRow, tbody tr.rgAltRow')) {
  if (row.querySelector('th') || (row.className || '').includes('rgFilter')) continue;
  const parsed = readHistoryRow(row);
  if (parsed) notes.push(parsed);
}
return { ok: true, notes, tableId: table.id || '' };
"""

NEXT_PAGE_JS = """
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim();
}
const table = document.getElementById(arguments[0])
  || document.querySelector('table[id*="rgHistory_rgHistory"][id*="_ctl00"]')
  || document.querySelector('table.rgMasterTable[id*="rgHistory"]');
if (!table) return { ok: false, reason: 'no-table' };
const radGrid = table.closest('.RadGrid') || table.parentElement;
const next = radGrid
  ? radGrid.querySelector('.rgPageNext:not(.rgDisabledPage), a.rgPageNext:not(.rgDisabledPage)')
  : null;
if (!next || (next.className || '').includes('rgDisabledPage')) {
  return { ok: false, reason: 'no-next' };
}
const before = norm(table.innerText || '').slice(0, 4000);
try { next.click(); } catch (e) { return { ok: false, reason: 'click-failed', detail: String(e) }; }
return { ok: true, before };
"""

READ_POLICY_ID_JS = """
try {
  if (window.frames && window.frames.length > 0) {
    const href = window.frames[0].location.href;
    const id = new URL(href).searchParams.get('policyid');
    if (id) return id;
  }
} catch (e) {}
try {
  return new URL(window.location.href).searchParams.get('policyid') || '';
} catch (e2) {}
return '';
"""

CLICK_HISTORY_TAB_JS = """
const stripId = String(arguments[0] || '');
function norm(s) {
  return (s || '').replace(/\\u00a0/g, ' ').replace(/\\s+/g, ' ').trim().toLowerCase();
}
function tabSelected(link) {
  const li = link && link.closest ? link.closest('li.rtsLI') : null;
  if (li && (li.className || '').includes('rtsSelected')) return true;
  return ((link.className || '').includes('rtsSelected'));
}
try {
  if (typeof $find === 'function' && stripId) {
    const strip = $find(stripId);
    if (strip && strip.get_tabs) {
      const tabs = strip.get_tabs();
      for (let i = 0; i < tabs.get_count(); i++) {
        const tab = tabs.getTab(i);
        if (norm(tab.get_text()) !== 'history') continue;
        if (tab.get_selected && tab.get_selected()) {
          return { ok: true, already: true, method: 'telerik' };
        }
        if (tab.click) {
          tab.click();
          return { ok: true, clicked: true, method: 'telerik-click' };
        }
      }
    }
  }
} catch (e) {}
const strip = stripId ? document.getElementById(stripId) : null;
if (!strip) return { ok: false, reason: 'no-strip' };
for (const link of strip.querySelectorAll('.rtsLink')) {
  const label = link.querySelector('.rtsTxt');
  if (!label || norm(label.innerText || label.textContent) !== 'history') continue;
  if (tabSelected(link)) return { ok: true, already: true, method: 'dom' };
  link.click();
  return { ok: true, clicked: true, method: 'dom-click' };
}
for (const txt of strip.querySelectorAll('.rtsTxt')) {
  if (norm(txt.innerText || txt.textContent) !== 'history') continue;
  const link = txt.closest('.rtsLink') || txt.closest('a');
  if (!link) continue;
  if (tabSelected(link)) return { ok: true, already: true, method: 'rtsTxt' };
  link.click();
  return { ok: true, clicked: true, method: 'rtsTxt-click' };
}
return { ok: false, reason: 'no-history-tab' };
"""

HISTORY_GRID_PRESENT_JS = """
return !!(
  document.getElementById(arguments[0])
  || document.querySelector('table[id*="rgHistory_rgHistory"][id*="_ctl00"]')
  || document.querySelector('table.rgMasterTable[id*="rgHistory"]')
);
"""

def _map_header_to_field(header: str) -> str | None:
    h = norm_header_key(header)
    for keys, field in _HEADER_FIELD_MAP:
        if any(k in h for k in keys):
            return field
    return None


def norm_header_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def normalize_note_row(
    quote_id: str,
    note_seq: int,
    raw: dict[str, Any],
    scraped_at: str,
    *,
    policy_id: str = "",
) -> dict[str, str]:
    return {
        "QuoteId": str(quote_id),
        "PolicyId": str(policy_id or raw.get("policyId") or ""),
        "HistoryId": str(raw.get("historyId") or ""),
        "NoteSeq": str(note_seq),
        "NoteDate": str(raw.get("noteDate") or ""),
        "Author": str(raw.get("author") or raw.get("authorLogin") or ""),
        "NoteType": str(raw.get("noteType") or ""),
        "NoteBody": str(raw.get("noteBody") or ""),
        "ScrapedAt": scraped_at,
    }


def read_policy_id_from_page(driver) -> str:
    try:
        return str(driver.execute_script(READ_POLICY_ID_JS) or "").strip()
    except Exception:
        return ""


def _history_grid_present(driver) -> bool:
    try:
        return bool(driver.execute_script(HISTORY_GRID_PRESENT_JS, HISTORY_GRID_TABLE_ID))
    except Exception:
        return False


def click_history_tab_asap(driver, *, timeout: float = 25.0, poll: float = 0.03) -> dict[str, Any]:
    """Poll every ~30ms and click History the instant the tab strip mounts."""
    from payment_core import POLICY_TABS_ID, _ensure_main_window

    _ensure_main_window(driver)
    driver.implicitly_wait(0)
    try:
        end = time.monotonic() + timeout
        last_reason = "no-strip"
        while time.monotonic() < end:
            result = driver.execute_script(CLICK_HISTORY_TAB_JS, POLICY_TABS_ID) or {}
            if result.get("ok"):
                return result
            last_reason = str(result.get("reason") or last_reason)
            time.sleep(poll)
        raise TimeoutException(f"History tab not clickable in {timeout:.0f}s ({last_reason})")
    finally:
        driver.implicitly_wait(2)


def _wait_history_grid(driver, *, timeout: float = 15.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _history_grid_present(driver):
            return
        time.sleep(0.05)
    WebDriverWait(driver, 3).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, HISTORY_GRID_READY_CSS))
    )


def open_policy_for_note_scrape(
    driver,
    quote_id: str,
    *,
    delay_seconds: float = 0,
    log_fn: Callable[[str], None] | None = None,
) -> str:
    """CK-1 fast path — non-blocking navigate + race to History (needs page_load_strategy=none)."""
    from payment_core import (
        POLICY_URL,
        _ensure_main_window,
        _page_error_text,
        normalize_quote_id,
    )

    qid = normalize_quote_id(quote_id)
    if not qid:
        raise RuntimeError("QuoteId is blank")
    _log = log_fn or (lambda msg: logger.info("%s", msg))

    _ensure_main_window(driver)
    url = POLICY_URL.format(quote_id=qid)
    _log(f"Loading policy page {url}")
    last_exc: Exception | None = None
    for attempt in range(1, 4):
        t0 = time.perf_counter()
        try:
            driver.get(url)
        except TimeoutException:
            pass
        try:
            tab = click_history_tab_asap(driver)
            tab_secs = time.perf_counter() - t0
            _log(
                f"History tab in {tab_secs:.2f}s"
                f" ({tab.get('method') or 'unknown'}"
                f"{', already open' if tab.get('already') else ''}"
                f"{f', retry {attempt}' if attempt > 1 else ''})"
            )
            if tab.get("clicked"):
                _wait_ajax(driver, timeout=6.0)
            _wait_history_grid(driver)
            total_secs = time.perf_counter() - t0
            _log(f"History grid ready in {total_secs:.2f}s")

            if "login.aspx" in (driver.current_url or "").lower():
                raise RuntimeError("Session expired — redirected to login")

            driver.implicitly_wait(0)
            try:
                err = _page_error_text(driver)
            finally:
                driver.implicitly_wait(2)
            if err:
                lowered = err.lower()
                if any(word in lowered for word in ("not found", "invalid", "denied", "access")):
                    raise RuntimeError(err)

            return read_policy_id_from_page(driver) or qid
        except TimeoutException as exc:
            last_exc = exc
            _log(f"History tab not ready (attempt {attempt}/3) — reload and retry")
            time.sleep(0.75 * attempt)
    raise last_exc or TimeoutException("History tab not clickable")


def open_history_tab_fast(driver) -> None:
    """Ensure History grid is open — skip work if CK-1 fast path already opened it."""
    if _history_grid_present(driver):
        return
    click_history_tab_asap(driver)
    if not _history_grid_present(driver):
        _wait_ajax(driver, timeout=6.0)
    _wait_history_grid(driver)


def _wait_ajax(driver, timeout: float = 15.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            busy = driver.execute_script(
                """
                try {
                  if (typeof GetAjaxManager === 'function') {
                    const m = GetAjaxManager();
                    if (m && m.get_isInProgress && m.get_isInProgress()) return true;
                  }
                } catch (e) {}
                return document.querySelector('.rgLoading, .raLoading') !== null;
                """
            )
            if not busy:
                return
        except Exception:
            return
        time.sleep(0.25)


def scrape_history_page(driver) -> dict[str, Any]:
    return driver.execute_script(SCRAPE_GRID_JS, HISTORY_GRID_TABLE_ID) or {
        "ok": False,
        "error": "empty scrape result",
        "notes": [],
    }


def scrape_all_history_notes(
    driver,
    *,
    quote_id: str = "",
    log_fn: Callable[[str], None] | None = None,
    max_pages: int = MAX_HISTORY_PAGES,
    notes_since: str | date | datetime | None = "",
) -> tuple[list[dict[str, str]], str]:
    """Open History tab and scrape History pages, optionally stopping at notes_since."""
    _log = log_fn or (lambda msg: logger.info("%s", msg))
    if not _history_grid_present(driver):
        _log("Open History tab")
        open_history_tab_fast(driver)
    policy_id = read_policy_id_from_page(driver)
    scraped_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    all_raw: list[dict[str, Any]] = []
    seen_page_sigs: set[str] = set()
    cutoff = parse_notes_since(notes_since)
    if cutoff:
        _log(f"Notes since {cutoff.isoformat()} (this date and newer)")

    for page_num in range(1, max_pages + 1):
        page = scrape_history_page(driver)
        if not page.get("ok"):
            if page_num == 1:
                raise RuntimeError(str(page.get("error") or "History grid scrape failed"))
            break
        notes = page.get("notes") or []
        sig = "|".join(
            f"{n.get('historyId')}|{n.get('noteDate')}|{n.get('noteBody', '')[:80]}"
            for n in notes[:3]
        )
        if sig and sig in seen_page_sigs:
            break
        if sig:
            seen_page_sigs.add(sig)
        if cutoff:
            kept, stop_paging = filter_notes_by_since(notes, cutoff)
            _log(
                f"History page {page_num}: {len(notes)} note row(s), "
                f"kept {len(kept)} on/after {cutoff.isoformat()}"
            )
            all_raw.extend(kept)
            if stop_paging:
                _log(
                    f"Stopped paging — remaining History notes are older than {cutoff.isoformat()}"
                )
                break
        else:
            _log(f"History page {page_num}: {len(notes)} note row(s)")
            all_raw.extend(notes)
        if not notes:
            break
        nxt = driver.execute_script(NEXT_PAGE_JS, HISTORY_GRID_TABLE_ID) or {}
        if not nxt.get("ok"):
            break
        _wait_ajax(driver)
        try:
            WebDriverWait(driver, 20).until(
                lambda d: (
                    d.execute_script(
                        """
                        const table = document.getElementById(arguments[0])
                          || document.querySelector('table[id*="rgHistory_rgHistory"][id*="_ctl00"]');
                        if (!table) return false;
                        return (table.innerText || '').replace(/\\s+/g,' ').trim()
                          !== (arguments[1] || '').replace(/\\s+/g,' ').trim();
                        """,
                        HISTORY_GRID_TABLE_ID,
                        nxt.get("before") or "",
                    )
                )
            )
        except TimeoutException:
            break

    normalized = [
        normalize_note_row(quote_id, idx, raw, scraped_at, policy_id=policy_id)
        for idx, raw in enumerate(all_raw, start=1)
    ]
    return normalized, scraped_at


def run_ck_10_scrape_history(
    driver,
    record: dict[str, str],
    *,
    quote_id: str = "",
    log_fn: Callable[[str], None] | None = None,
    notes_since: str = "",
) -> dict[str, Any]:
    qid = quote_id or str(record.get("QuoteId") or record.get("quote_id") or "").strip()
    cutoff_raw = (
        notes_since
        or str(record.get("notes_since") or record.get("NotesSince") or "").strip()
    )
    cutoff = parse_notes_since(cutoff_raw)
    try:
        notes, scraped_at = scrape_all_history_notes(
            driver,
            quote_id=qid,
            log_fn=log_fn,
            notes_since=cutoff_raw,
        )
        status = "success"
        if cutoff:
            msg = (
                f"Scraped {len(notes)} History note row(s) "
                f"on/after {cutoff.isoformat()}"
            )
        else:
            msg = f"Scraped {len(notes)} History note row(s)"
        return {
            "status": status,
            "message": msg,
            "ck10_outcome": "done",
            "NoteCount": str(len(notes)),
            "ScrapedAt": scraped_at,
            "_history_notes": notes,
            "_history_manifest": {
                "QuoteId": qid,
                "Status": status,
                "NoteCount": str(len(notes)),
                "ErrorMessage": "",
                "ScrapedAt": scraped_at,
            },
        }
    except Exception as exc:
        logger.exception("CK-10 failed for %s", qid)
        scraped_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        return {
            "status": "error",
            "message": str(exc),
            "ck10_outcome": "error",
            "NoteCount": "0",
            "ScrapedAt": scraped_at,
            "_history_notes": [],
            "_history_manifest": {
                "QuoteId": qid,
                "Status": "error",
                "NoteCount": "0",
                "ErrorMessage": str(exc),
                "ScrapedAt": scraped_at,
            },
        }


class _StagingCsvWriter:
    """Append rows to a single staging CSV per worker."""

    def __init__(
        self,
        base_dir: Path,
        *,
        headers: tuple[str, ...],
        prefix: str,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.headers = headers
        self.path = self.base_dir / f"{prefix}.csv"
        self._total_rows = 0
        self._handle = None
        self._writer: csv.DictWriter | None = None
        self._open()

    def _open(self) -> None:
        exists = self.path.is_file() and self.path.stat().st_size > 0
        self._handle = self.path.open("a", newline="", encoding=CSV_OUTPUT_ENCODING)
        self._writer = csv.DictWriter(self._handle, fieldnames=self.headers, extrasaction="ignore")
        if not exists:
            self._writer.writeheader()

    def write_row(self, row: dict[str, str]) -> None:
        if self._writer is None:
            return
        self._writer.writerow({h: row.get(h, "") for h in self.headers})
        self._total_rows += 1
        if self._handle is not None:
            self._handle.flush()

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None
            self._writer = None

    @property
    def total_rows(self) -> int:
        return self._total_rows


_worker_note_writers: dict[tuple[str, int], _StagingCsvWriter] = {}
_worker_manifest_writers: dict[tuple[str, int], _StagingCsvWriter] = {}


def _writer_key(runs_dir: Path | str, worker_id: int) -> tuple[str, int]:
    return (str(Path(runs_dir).resolve()), int(worker_id))


def get_worker_notes_writer(runs_dir: Path | str, worker_id: int) -> _StagingCsvWriter:
    key = _writer_key(runs_dir, worker_id)
    writer = _worker_note_writers.get(key)
    if writer is None:
        base = Path(runs_dir) / HISTORY_NOTES_SUBDIR / f"worker_{worker_id}"
        writer = _StagingCsvWriter(base, headers=NOTES_CSV_HEADERS, prefix="notes")
        _worker_note_writers[key] = writer
    return writer


def get_worker_manifest_writer(runs_dir: Path | str, worker_id: int) -> _StagingCsvWriter:
    key = _writer_key(runs_dir, worker_id)
    writer = _worker_manifest_writers.get(key)
    if writer is None:
        base = Path(runs_dir) / HISTORY_NOTES_SUBDIR / f"worker_{worker_id}"
        writer = _StagingCsvWriter(base, headers=MANIFEST_CSV_HEADERS, prefix="manifest")
        _worker_manifest_writers[key] = writer
    return writer


def _append_rows_locked(path: Path, headers: tuple[str, ...], rows: list[dict[str, str]]) -> None:
    """Append note/manifest rows to the live export file (safe for multi-worker runs)."""
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(path.suffix + ".lock")
    acquired = False
    for _ in range(200):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            acquired = True
            break
        except FileExistsError:
            time.sleep(0.025)
        except (PermissionError, OSError):
            # OneDrive / AV can deny O_EXCL on Downloads while another worker writes.
            time.sleep(0.05)
    if not acquired:
        logger.warning("Could not lock notes export %s — skipping append", path.name)
        return
    try:
        write_header = not path.is_file() or path.stat().st_size == 0
        last_err: OSError | None = None
        for _ in range(8):
            try:
                with path.open("a", newline="", encoding=CSV_OUTPUT_ENCODING) as handle:
                    writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
                    if write_header:
                        writer.writeheader()
                    for row in rows:
                        writer.writerow({h: row.get(h, "") for h in headers})
                    handle.flush()
                last_err = None
                break
            except (PermissionError, OSError) as exc:
                last_err = exc
                time.sleep(0.05)
        if last_err is not None:
            logger.warning("Could not append notes export %s: %s", path.name, last_err)
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def persist_history_notes_from_result(
    result: dict[str, Any],
    runs_dir: Path | str,
    worker_id: int,
    *,
    export_path: Path | str | None = None,
    manifest_export_path: Path | str | None = None,
) -> None:
    """Write scraped notes/manifest from process_quote_row result to worker staging CSVs."""
    notes = result.pop("_history_notes", None)
    manifest = result.pop("_history_manifest", None)
    if notes is None and manifest is None:
        return
    notes_writer = get_worker_notes_writer(runs_dir, worker_id)
    manifest_writer = get_worker_manifest_writer(runs_dir, worker_id)
    note_rows: list[dict[str, str]] = []
    if notes:
        for row in notes:
            notes_writer.write_row(row)
            note_rows.append(row)
    manifest_row: dict[str, str] | None = None
    if manifest:
        manifest_row = dict(manifest)
        manifest_row["WorkerId"] = str(worker_id)
        manifest_writer.write_row(manifest_row)
    if export_path and note_rows:
        _append_rows_locked(Path(export_path), NOTES_CSV_HEADERS, note_rows)
    if manifest_export_path and manifest_row:
        _append_rows_locked(Path(manifest_export_path), MANIFEST_CSV_HEADERS, [manifest_row])


def close_worker_writers(runs_dir: Path | str, worker_id: int) -> None:
    key = _writer_key(runs_dir, worker_id)
    for store in (_worker_note_writers, _worker_manifest_writers):
        writer = store.pop(key, None)
        if writer is not None:
            writer.close()


def _iter_staging_files(runs_dir: Path, prefix: str) -> list[Path]:
    root = runs_dir / HISTORY_NOTES_SUBDIR
    if not root.is_dir():
        return []
    files = sorted(p for p in root.glob(f"worker_*/{prefix}.csv") if p.is_file())
    if not files:
        files = sorted(p for p in root.glob(f"worker_*/{prefix}_part*.csv") if p.is_file())
    return files


def notes_export_paths_for_input(csv_path: Path | str, output_dir: Path | str | None = None) -> tuple[Path, Path]:
    """Live export paths next to the run input file."""
    src = Path(csv_path)
    out_dir = Path(output_dir) if output_dir else src.parent
    stem = src.stem or "notes"
    return (
        out_dir / f"{stem}{NOTES_EXPORT_SUFFIX}",
        out_dir / f"{stem}{MANIFEST_EXPORT_SUFFIX}",
    )


def _write_notes_csv_header(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding=CSV_OUTPUT_ENCODING) as handle:
        writer = csv.DictWriter(handle, fieldnames=NOTES_CSV_HEADERS, extrasaction="ignore")
        writer.writeheader()
    return path


def _merge_staging_files(
    staging_files: list[Path],
    output_dir: Path,
    output_filename: str,
    *,
    headers: tuple[str, ...],
) -> Path | None:
    if not staging_files:
        return None
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / output_filename
    with out_path.open("w", newline="", encoding=CSV_OUTPUT_ENCODING) as out_handle:
        writer = csv.DictWriter(out_handle, fieldnames=headers, extrasaction="ignore")
        writer.writeheader()
        for staging in staging_files:
            with staging.open("r", newline="", encoding="utf-8-sig") as handle:
                reader = csv.DictReader(handle)
                for row in reader:
                    writer.writerow(row)
    return out_path


def finalize_history_notes_export(
    runs_dir: Path | str,
    output_dir: Path | str,
    input_stem: str,
) -> dict[str, Any]:
    """Merge worker staging files into one notes CSV next to the input file."""
    runs_path = Path(runs_dir)
    out_dir = Path(output_dir)
    stem = str(input_stem or "notes").strip() or "notes"
    notes_path = out_dir / f"{stem}{NOTES_EXPORT_SUFFIX}"
    manifest_path = out_dir / f"{stem}{MANIFEST_EXPORT_SUFFIX}"

    merged_notes = _merge_staging_files(
        _iter_staging_files(runs_path, "notes"),
        out_dir,
        notes_path.name,
        headers=NOTES_CSV_HEADERS,
    )
    if merged_notes is None:
        merged_notes = _write_notes_csv_header(notes_path)
    manifest_rows: list[dict[str, str]] = []
    for staging in _iter_staging_files(runs_path, "manifest"):
        with staging.open("r", newline="", encoding="utf-8-sig") as handle:
            manifest_rows.extend(list(csv.DictReader(handle)))
    if manifest_rows:
        with manifest_path.open("w", newline="", encoding=CSV_OUTPUT_ENCODING) as handle:
            writer = csv.DictWriter(handle, fieldnames=MANIFEST_CSV_HEADERS, extrasaction="ignore")
            writer.writeheader()
            for row in manifest_rows:
                writer.writerow(row)

    note_rows = 0
    if merged_notes is not None and merged_notes.is_file():
        note_rows = max(0, sum(1 for _ in merged_notes.open(encoding="utf-8-sig")) - 1)

    notes_csv = str(merged_notes) if merged_notes is not None else ""
    return {
        "notes_csv": notes_csv,
        "notes_parts": [notes_csv] if notes_csv else [],
        "manifest_csv": str(manifest_path) if manifest_rows else "",
        "note_rows": note_rows,
        "policies": len(manifest_rows),
    }
