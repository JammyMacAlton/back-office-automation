"""Load hub bots.json and each bot's bot_manifest.json; import adapters."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from paths import hub_root
except ImportError:  # package-style import from adapters
    from command_center.paths import hub_root  # type: ignore[no-redef]

HUB_ROOT = hub_root()
DEFAULT_BOTS_JSON = HUB_ROOT / "bots.json"


@dataclass
class BotEntry:
    id: str
    folder: str
    enabled: bool
    root: Path
    manifest: dict[str, Any] = field(default_factory=dict)
    adapter: Any = None


def _load_adapter(bot_root: Path, adapter_rel_path: str, bot_id: str) -> Any:
    """Import bots/<Name>/adapter.py under a bot-scoped module name.

    Uses spec_from_file_location (not sys.path + `import adapter`) so two
    bots' adapter.py files — both literally named "adapter.py" — never
    collide in sys.modules.
    """
    adapter_path = bot_root / adapter_rel_path
    if not adapter_path.is_file():
        raise FileNotFoundError(f"adapter not found: {adapter_path}")
    unique_name = f"_bot_adapter_{bot_id.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(unique_name, adapter_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not load adapter spec: {adapter_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[unique_name] = module
    spec.loader.exec_module(module)
    adapter = getattr(module, "adapter", None)
    if adapter is None:
        adapter_cls = getattr(module, "BotAdapter", None)
        if adapter_cls is None:
            raise ImportError(
                f"{adapter_path} exposes neither `adapter` nor `BotAdapter`"
            )
        adapter = adapter_cls()
    return adapter


def ensure_adapter(entry: BotEntry) -> BotEntry:
    """Import a bot adapter on first use (run, template, etc.). Idempotent."""
    if entry.adapter is not None or entry.manifest.get("_load_error"):
        return entry
    try:
        entry.adapter = _load_adapter(
            entry.root, entry.manifest.get("adapter", "adapter.py"), entry.id
        )
    except Exception as exc:  # noqa: BLE001 — surface as disabled/error, don't crash the hub
        entry.manifest.setdefault("name", entry.manifest.get("name", entry.folder))
        entry.manifest["_load_error"] = str(exc)
    return entry


def load_registry(
    bots_json: Path | None = None, *, load_adapters: bool = False
) -> list[BotEntry]:
    """Read bots.json and each enabled bot's manifest.

    Adapters are heavy (selenium/pandas chains) — skipped by default so the
    window can appear immediately. Call ensure_adapter() before running a bot.
    """
    root = hub_root()
    path = bots_json or (root / "bots.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    bots_root = root / data.get("bots_root", "bots")

    entries: list[BotEntry] = []
    for item in data.get("bots", []):
        if not item.get("enabled", True):
            continue
        bot_id = item["id"]
        folder = item["folder"]
        bot_root = bots_root / folder
        manifest_path = bot_root / "bot_manifest.json"
        manifest: dict[str, Any] = {}
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        entry = BotEntry(
            id=bot_id,
            folder=folder,
            enabled=True,
            root=bot_root,
            manifest=manifest,
            adapter=None,
        )
        if load_adapters:
            ensure_adapter(entry)
        entries.append(entry)
    return entries


def get_bot(bot_id: str, bots_json: Path | None = None) -> BotEntry | None:
    for entry in load_registry(bots_json):
        if entry.id == bot_id:
            return entry
    return None
