"""Structured step telemetry for Clark Kent runs.

Writes one JSON object per pipeline step to ``steps_worker_<id>.jsonl`` beside the
worker's text log, so a live tailer can follow a run without parsing prose.

Fed by ``_ck_log`` in payment_core, which attaches ``ck_step`` / ``ck_quote`` /
``ck_detail`` to the LogRecord. Records without ``ck_step`` are ignored, so ordinary
log lines stay out of the stream.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path


class StepEmitHandler(logging.Handler):
    """Append one JSON line per pipeline step. Never raises into the bot."""

    def __init__(self, path: str | Path, worker_id: int, run_id: str = "") -> None:
        super().__init__()
        self._path = Path(path)
        self._worker_id = worker_id
        self._run_id = run_id
        # quote_id -> monotonic clock at its previous step, for elapsed_ms
        self._last_seen: dict[str, float] = {}

    def emit(self, record: logging.LogRecord) -> None:
        step = getattr(record, "ck_step", "")
        if not step:
            return
        try:
            self._write(record, str(step))
        except Exception:
            # A telemetry failure must never fail a run.
            self.handleError(record)

    def _write(self, record: logging.LogRecord, step: str) -> None:
        quote = str(getattr(record, "ck_quote", "") or "")
        detail = getattr(record, "ck_detail", None)

        now = time.monotonic()
        previous = self._last_seen.get(quote)
        self._last_seen[quote] = now

        payload: dict[str, object] = {
            "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "run_id": self._run_id,
            "worker": self._worker_id,
            "quote_id": quote,
            "step": step,
            "ok": record.levelno < logging.WARNING,
            "detail": str(detail) if detail is not None else record.getMessage(),
        }
        if previous is not None:
            # Time since this quote's previous step — in practice, that step's duration.
            payload["elapsed_ms"] = round((now - previous) * 1000)
        url = getattr(record, "ck_url", "")
        if url:
            payload["url"] = str(url)

        line = json.dumps(payload, ensure_ascii=False)
        # Reopened per record so a tailer sees each step and a crash leaves the file intact.
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
