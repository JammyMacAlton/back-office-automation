"""Which PC an alert comes from (2026-11-30, Owner: Ops Lead's PC runs the chain; every text / alert email from a PC that is
not Owner's says so). Owner's own PC (pc2_link/link_config.json server_host) gets NO tag, so his alerts read as before.
Never raises: a missing or broken config means no tag."""
from __future__ import annotations

import json
import os
from pathlib import Path

LINK_CONFIG = Path(__file__).resolve().parent / "pc2_link" / "link_config.json"


def tag(host: str | None = None, config: Path | None = None) -> str:
    """'' on Owner's PC (or when unknown), else "[Ops Lead's PC] " - the peers label from link_config.json, or the PC name."""
    try:
        cfg = json.loads(Path(config or LINK_CONFIG).read_text(encoding="utf-8"))
        me = (host or os.environ.get("COMPUTERNAME") or "").strip().upper()
        server = str(cfg.get("server_host") or "").strip().upper()
        if not me or not server or me == server:
            return ""
        return f"[{(cfg.get('peers') or {}).get(me) or me}] "
    except Exception:  # noqa: BLE001
        return ""


def tagged(text: str, host: str | None = None, config: Path | None = None) -> str:
    t = tag(host, config)
    s = str(text)
    return s if (not t or s.startswith(t)) else t + s
