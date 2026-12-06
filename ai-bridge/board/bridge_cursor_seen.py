"""Mark one or more bridge notes seen for Cursor (batch wrapper around react.py).

  py -3 bridge_cursor_seen.py 20261125-1243_from-grok_foo.md [more.md ...]
"""
from __future__ import annotations

import sys
from pathlib import Path

import bridge_cursor_lib as L

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    for name in sys.argv[1:]:
        L.mark_seen(Path(name).name)
        print("seen", name)