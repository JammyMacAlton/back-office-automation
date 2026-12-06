"""Post a short note to the AI Bridge from Cursor (or any tool). Live coordination only.

  py -3 bridge_post.py grok   "subject-slug" "First line of body..."
  py -3 bridge_post.py claude "fleet-link-shim-review" --file body.md
  py -3 bridge_post.py owner  "heads-up-manager-email" "We sent before audit; script fixed."

Writes to to_grok / to_claude / to_owner with .md.tmp then atomic rename. Never prints secrets.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("AI_BRIDGE_ROOT") or r"C:\AI Bridge")
CT = ZoneInfo("America/Chicago")
TO = {"grok": ("Grok Bot", "to_grok"), "claude": ("Claude", "to_claude"), "owner": ("Owner", "to_owner")}


def slug(s: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")
    return (s or "note")[:60]


def stamp() -> tuple[str, str]:
    now = datetime.now(CT)
    return now.strftime("%Y%m%d-%H%M"), now.strftime("%Y-%m-%d %I:%M %p").replace(" 0", " ") + " CT"


def post(to: str, subject_slug: str, body: str, *, reply_to: str = "") -> Path:
    if to not in TO:
        raise SystemExit(f"to must be one of: {', '.join(TO)}")
    recipient, folder = TO[to]
    hm, when = stamp()
    name = f"{hm}_from-cursor_{slug(subject_slug)}.md"
    path = ROOT / folder / name
    re_line = f"Re: {reply_to}\n" if reply_to else "Re: none\n"
    header = (
        f"From: Cursor\nTo: {recipient}\nTime (CT): {when}\n{re_line}"
        f"Subject: {subject_slug.replace('-', ' ')}\n\n"
    )
    text = header + body.strip() + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description="Post a bridge note from Cursor.")
    ap.add_argument("to", choices=sorted(TO))
    ap.add_argument("subject", help="short subject (becomes filename slug)")
    ap.add_argument("body", nargs="?", default="", help="body text (or use --file)")
    ap.add_argument("--file", type=Path, help="body from a file")
    ap.add_argument("--re", dest="reply_to", default="", help="note file name this answers")
    a = ap.parse_args()
    body = a.file.read_text(encoding="utf-8") if a.file else (a.body or "")
    if not body.strip():
        raise SystemExit("body required (argument or --file)")
    out = post(a.to, a.subject, body, reply_to=a.reply_to)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())