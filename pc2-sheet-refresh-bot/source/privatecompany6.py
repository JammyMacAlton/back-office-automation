from __future__ import annotations

import csv
import json
import logging
import time
from datetime import date, timedelta
from pathlib import Path

import requests

log = logging.getLogger("pc2_sheet_refresh")

BASE = "https://<privatecompany6-host>"

# Fallback template-tag ids for PC2 Trans card <PC2_TRANS_CARD_ID> (verified from card metadata 2026-10-07)
PC2_TRANS_TAG_IDS = {
    "from_date": "<PRIVATECOMPANY6_TAG_ID>",
    "to_date": "<PRIVATECOMPANY6_TAG_ID>",
}


# Transient-network retry for every PrivateCompany6 call (DNS NameResolutionError, connection reset, timeouts,
# HTTP 5xx / 429). Default 6 attempts; waits 10, 20, 30, 40, 50 s (= 150 s of waiting) between them.
RETRY_ATTEMPTS = 6
RETRY_BASE_SECONDS = 10


class TransientHTTPError(requests.HTTPError):
    pass


def configure_retry(attempts: int | None = None, base_seconds: int | None = None) -> None:
    global RETRY_ATTEMPTS, RETRY_BASE_SECONDS
    if attempts:
        RETRY_ATTEMPTS = max(1, int(attempts))
    if base_seconds is not None:
        RETRY_BASE_SECONDS = max(0, int(base_seconds))


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, TransientHTTPError):
        return True
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return True  # includes NameResolutionError / getaddrinfo failures, resets, read timeouts
    if isinstance(exc, requests.exceptions.ChunkedEncodingError):
        return True
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return exc.response.status_code >= 500 or exc.response.status_code == 429
    return False


def _raise_for_status(resp) -> None:
    if resp.status_code >= 500 or resp.status_code == 429:
        raise TransientHTTPError(f"HTTP {resp.status_code} from {resp.url}", response=resp)
    resp.raise_for_status()


def with_retry(fn, label: str, attempts: int | None = None, base_seconds: int | None = None, sleep=time.sleep):
    """Call fn(); on a transient network error wait base*n seconds and retry (logged). Other errors raise at once."""
    attempts = attempts or RETRY_ATTEMPTS
    base = RETRY_BASE_SECONDS if base_seconds is None else base_seconds
    for n in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            if not is_transient(exc) or n >= attempts:
                if is_transient(exc):
                    log.error("PrivateCompany6 %s: still failing after %s attempt(s): %s", label, n, _short(exc))
                raise
            wait = base * n
            log.warning("PrivateCompany6 %s: transient network error (%s) - retry %s/%s in %ss",
                        label, _short(exc), n + 1, attempts, wait)
            sleep(wait)
    raise RuntimeError("unreachable")  # pragma: no cover


def _short(exc: BaseException) -> str:
    text = str(exc)
    for key in ("NameResolutionError", "getaddrinfo failed", "Read timed out", "Connection aborted", "HTTP "):
        if key in text:
            i = text.find(key)
            return f"{type(exc).__name__}: {text[i:i + 120]}"
    return f"{type(exc).__name__}: {text[:160]}"


def card_template_tags(card_id: str, timeout: int = 60) -> dict:
    """Return native-query template tags {name: {id, type, ...}} for a public card."""

    def _get():
        r = requests.get(f"{BASE}/api/public/card/{card_id}", timeout=timeout)
        _raise_for_status(r)
        return r

    resp = with_retry(_get, f"card metadata {card_id[:8]}")
    data = resp.json()
    return ((data.get("dataset_query") or {}).get("native") or {}).get("template-tags") or {}


def date_params(card_id: str, values: dict[str, str]) -> list[dict]:
    """Build PrivateCompany6 public-API parameters for date template tags, e.g. {"from_date": "2026-09-23"}."""
    try:
        tags = card_template_tags(card_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not read card metadata (%s); using known tag ids", exc)
        tags = {}
    params = []
    for name, value in values.items():
        tag = tags.get(name) or {}
        tag_id = tag.get("id") or PC2_TRANS_TAG_IDS.get(name)
        if not tag_id:
            raise KeyError(f"Template tag {name!r} not found on card {card_id}; tags={list(tags)}")
        params.append(
            {
                "type": "date/single",
                "value": value,
                "target": ["variable", ["template-tag", name]],
                "id": tag_id,
            }
        )
    return params


def download_public_csv(card_id: str, dest: Path, parameters: list | None = None, timeout: int = 900) -> Path:
    """
    Download a PrivateCompany6 public question as CSV (streamed to disk).
    parameters: PrivateCompany6 parameter list; sent as GET ?parameters=<json> (POST is 404 on this server).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = f"{BASE}/api/public/card/{card_id}/query/csv"
    query = {"parameters": json.dumps(parameters)} if parameters else None
    log.info(
        "Downloading PrivateCompany6 CSV card=%s -> %s%s",
        card_id,
        dest,
        f" params={json.dumps([(p['target'][1][1], p['value']) for p in parameters])}" if parameters else " (no params)",
    )
    tmp = dest.with_suffix(dest.suffix + ".part")

    def _download():
        with requests.get(url, params=query, timeout=(30, timeout), stream=True) as resp:
            _raise_for_status(resp)
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=1 << 20):
                    if chunk:
                        fh.write(chunk)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise requests.ConnectionError(f"empty CSV body for card {card_id}")

    with_retry(_download, f"CSV {dest.name}")
    tmp.replace(dest)
    log.info("Saved %s (%s bytes)", dest, dest.stat().st_size)
    return dest


def pc2_trans_window(today: date | None = None, days: int = 14) -> tuple[date, date]:
    end = today or date.today()
    begin = end - timedelta(days=days)
    return begin, end


def csv_date_stats(path: Path, date_col: int = 0) -> tuple[int, str | None, str | None]:
    """Stream a CSV: (data_rows, min YYYY-MM-DD, max YYYY-MM-DD) from date_col."""
    n = 0
    mn = mx = None
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        r = csv.reader(fh)
        next(r, None)
        for row in r:
            n += 1
            if date_col < len(row):
                d = row[date_col][:10]
                if len(d) == 10 and d[4] == "-" and d[7] == "-":
                    if mn is None or d < mn:
                        mn = d
                    if mx is None or d > mx:
                        mx = d
    return n, mn, mx


def newest_matching(folder: Path, patterns: list[str]) -> Path | None:
    matches: list[Path] = []
    for pat in patterns:
        matches.extend(folder.glob(pat))
    if not matches:
        return None
    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0]
