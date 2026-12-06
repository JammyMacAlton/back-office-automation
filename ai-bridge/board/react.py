r"""Add a "seen" reaction to a bridge note, shown under it on the Bridge Board. Reactions never ping or pop up.

  py -3.12 "C:\AI Bridge\board\react.py" <note file name> [emoji] [who]
  e.g.  react.py 20261026-1805_from-grok_testing.md 👍 Claude

Stored in C:\AI Bridge\reactions\<note file name>.json as a list of {by, emoji, at}.
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ.get("AI_BRIDGE_ROOT") or r"C:\AI Bridge")
NAME_RE = re.compile(r"^\d{8}-\d{4}_from-[a-z]+_.+\.md$", re.I)


def react(note: str, emoji: str = "👍", who: str = "Claude", root: Path = None) -> dict:
    root = root or ROOT
    note = Path(note).name
    if not NAME_RE.match(note):
        raise ValueError(f"not a bridge note name: {note}")
    d = root / "reactions"
    d.mkdir(exist_ok=True)
    p = d / (note + ".json")
    try:
        items = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        items = []
    rec = {"by": who[:20], "emoji": emoji[:8], "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    items = [i for i in items if i.get("by") != rec["by"]] + [rec]     # one reaction per person, latest wins
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return rec


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        sys.exit(2)
    emoji = a[1] if len(a) > 1 and a[1] not in ("-", "ok", "") else "👍"     # "-" = default (no emoji typing needed)
    print(react(a[0], emoji, a[2] if len(a) > 2 else "Claude"))
