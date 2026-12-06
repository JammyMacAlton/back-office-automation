"""
Template BotAdapter stub.

Copy bots/_template → bots/<New Bot Name>/, then implement against
docs/BOT_PLUGIN_CONTRACT.md. Register the new folder in hub bots.json.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class BotAdapter:
    def __init__(self) -> None:
        self._root = Path(__file__).resolve().parent
        self._jobs: dict[str, dict[str, Any]] = {}

    def get_info(self) -> dict:
        # CLAUDE / author: load bot_manifest.json or hardcode mirror
        return {
            "id": "example-bot",
            "name": "Example Bot",
            "capabilities": ["example"],
        }

    def validate(self, job: dict) -> list[str]:
        errors: list[str] = []
        csv_path = job.get("csv_path")
        if not csv_path:
            errors.append("csv_path is required")
        elif not Path(csv_path).is_file():
            errors.append(f"csv_path not found: {csv_path}")
        return errors

    def start(self, job: dict, event_queue) -> str:
        # CLAUDE / author: spawn real workers; push events to event_queue
        raise NotImplementedError("Template adapter.start — replace with real bot wiring")

    def stop(self, job_id: str) -> None:
        raise NotImplementedError("Template adapter.stop — replace with real bot wiring")

    def status(self, job_id: str) -> dict:
        return self._jobs.get(
            job_id,
            {"state": "error", "counters": {}, "message": "unknown job_id"},
        )


adapter = BotAdapter()
