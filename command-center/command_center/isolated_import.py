"""
Load a bot's source modules in isolation.

Every bot under bots/<Name>/source/ uses the same plain filenames
(config.py, tracking.py, crm_bot.py, worker.py), and crm_bot.py/worker.py
do plain sibling imports like `from config import ...`. If Command Center
ever imports two bots' modules the naive way (sys.path.insert + `import
config`), the second bot's module silently replaces the first in
sys.modules — a running PrivateCompany1 job could end up bound to CRMPC2's config,
or vice versa.

`load_bot_chain` avoids that: for one bot, it inserts only that bot's
source/ directory on sys.path, force-reimports the requested modules
fresh (in the order given, so `crm_bot`'s `from config import ...` binds
to *this* bot's config while it's executing), stashes copies under
bot-scoped unique names for the caller to hold onto safely, then restores
sys.path and whatever those bare names pointed to before. Only ever call
this from the parent process (worker subprocesses use bot_runner.py's
trampoline instead, which gets its own clean interpreter).
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType


def load_bot_chain(
    source_dir: Path, module_names: list[str], bot_tag: str
) -> dict[str, ModuleType]:
    """
    Import <source_dir>/<name>.py for each name in module_names, in order,
    isolated from any other bot's same-named modules. Returns
    {name: module}. Also caches each under sys.modules[f"{bot_tag}_{name}"]
    for convenience/debugging — hold the returned dict rather than
    re-importing by bare name later.
    """
    for name in module_names:
        if not (Path(source_dir) / f"{name}.py").is_file():
            raise FileNotFoundError(f"{name}.py not found under {source_dir}")

    saved_path = list(sys.path)
    saved_bare = {name: sys.modules.get(name) for name in module_names}
    result: dict[str, ModuleType] = {}
    try:
        sys.path.insert(0, str(source_dir))
        for name in module_names:
            sys.modules.pop(name, None)
        for name in module_names:
            module = importlib.import_module(name)
            result[name] = module
            sys.modules[f"{bot_tag}_{name}"] = module
        return result
    finally:
        sys.path[:] = saved_path
        for name, mod in saved_bare.items():
            if mod is not None:
                sys.modules[name] = mod
            else:
                sys.modules.pop(name, None)
