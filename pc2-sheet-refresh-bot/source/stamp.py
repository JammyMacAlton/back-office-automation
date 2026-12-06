from __future__ import annotations

from datetime import datetime


def sheet_stamp(prefix: str, when: datetime | None = None) -> str:
    """Tab stamp like 'PrivateCompany3BOB 10-6 3-38pm' (no leading zeros on M/D/h)."""
    now = when or datetime.now()
    h12 = now.hour % 12 or 12
    ampm = "pm" if now.hour >= 12 else "am"
    return f"{prefix} {now.month}-{now.day} {h12}-{now.minute:02d}{ampm}"
