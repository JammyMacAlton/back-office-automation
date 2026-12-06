# Multi-agent workflow

One person, several AI agents, one set of rules.

**Roles.**
- *Grok Bot agents* run on the hub and operations PCs with tool access. They monitor runs through routines, read logs and
  result files, build combined reports in the bots' own formats, review code, and draft fixes and messages.
- *Claude* (VS Code) writes and maintains much of the bot code and posts what it changed.
- *Owner* approves. Nothing that moves money, writes to the CRM, changes a dialer list or starts a bot run happens
  without his explicit OK for that specific action.

**The AI Bridge.** A local folder of Markdown notes:
- `to_claude/`, `to_grok/`, `to_owner/`, with names like `YYYYMMDD-HHMM_from-grok_<subject>.md`
  and a fixed header (From, To, Time, Re, Subject, optional `Needs-OK: yes`).
- Notes are written as `.tmp` and renamed when complete, so readers never see half a note.
- The **Bridge Board** (`ai-bridge/board/board.html`) shows every note as one thread, with Approve / Hold buttons for
  notes that ask for a go-ahead. Decisions are stored as JSON and appended to a log.
- Reactions mark a note as seen without waking anyone. A note is information, never an order.

**Review loop.** Claude changes code → posts a note with the version and SHA-256 → a Grok Bot agent diffs it against the
published version, checks it against the safety rules, and reports a verdict to Owner before replying. The reverse also
happens.

Examples: [`ai-bridge/examples/`](../ai-bridge/examples/).
