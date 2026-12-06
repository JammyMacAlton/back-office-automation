"""Structured step telemetry for NEW CONVERSION BOT runs.

Writes one JSON object per line to ``steps.jsonl`` in the run's output dir, so a
live tailer can follow a conversion without parsing prose.

Schema matches the Clark Kent sidecar (bots/Remove Processed Payments Bot/source/
step_emit.py) so one reader handles both. Two deliberate differences:

* NC workers are threads sharing one process, so all of them append to a single
  file and every write takes a lock. (Clark Kent runs a process per worker, each
  owning its own file, so it needs no lock.)
* NC has no ``logging`` setup, so this is a plain writer rather than a Handler.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

STEPS_FILENAME = "steps.jsonl"


class StepEmitWriter:
    """Append one JSON line per step. Thread-safe. Never raises into the bot."""

    def __init__(self, output_dir: str | Path, run_id: str = "") -> None:
        self._path = Path(output_dir) / STEPS_FILENAME
        self._run_id = run_id or datetime.now().strftime("%Y%m%d_%H%M%S")
        self._lock = threading.Lock()
        self._last_seen: dict[str, float] = {}

    @property
    def path(self) -> Path:
        return self._path

    def write(
        self,
        step: str,
        detail: str,
        *,
        quote_id: str = "",
        ok: bool = True,
        worker: int | str = "",
        **fields: object,
    ) -> None:
        import time

        try:
            key = str(quote_id or worker or "")
            now = time.monotonic()
            payload: dict[str, object] = {
                "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                "run_id": self._run_id,
                "worker": worker,
                "quote_id": str(quote_id or ""),
                "step": str(step),
                "ok": bool(ok),
                "detail": str(detail),
            }
            with self._lock:
                previous = self._last_seen.get(key)
                self._last_seen[key] = now
                if previous is not None:
                    payload["elapsed_ms"] = round((now - previous) * 1000)
                for k, v in fields.items():
                    if v not in ("", None):
                        payload[k] = v
                line = json.dumps(payload, ensure_ascii=False)
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        except Exception:
            # Telemetry must never fail a conversion run.
            pass
