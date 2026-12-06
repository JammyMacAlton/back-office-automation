"""
Process entry-point trampoline for spawned bot workers.

Each bot's worker.scrape_worker runs in its own OS process (multiprocessing,
spawn method on Windows). This module's only job is to be the `target` of
that Process: on start, in the *child* interpreter, it puts only the one
bot's source/ directory on sys.path and imports `worker` fresh there. That
keeps two different bots' identically-named source modules from ever being
visible to each other, without needing any of the isolated_import.py
juggling inside the child (each child gets its own interpreter — there is
nothing to collide with as long as nothing else touches sys.path first).

Import-time side effects are deliberately kept at zero here: multiprocessing
re-imports whatever module the target function's __module__ points at, and
if that import ever triggered registry/adapter loading, every spawned
worker would re-run the whole isolated-import dance for both bots on
startup. Keep this file to plain function definitions only.
"""

from __future__ import annotations

import sys
from pathlib import Path


def run_worker(source_dir: str, worker_kwargs: dict) -> None:
    """Import <source_dir>/worker.py fresh in this process and call scrape_worker(**worker_kwargs)."""
    src = Path(source_dir)
    if src.is_dir():
        bot_root = src.parent
        hub = bot_root.parent.parent
        if (bot_root / "bot_manifest.json").is_file() and (hub / "bots.json").is_file():
            hub_str = str(hub)
            if hub_str not in sys.path:
                sys.path.insert(0, hub_str)
    if source_dir not in sys.path:
        sys.path.insert(0, source_dir)
    import worker as _worker_mod  # noqa: PLC0415 (must import after sys.path insert)

    _worker_mod.scrape_worker(**worker_kwargs)
