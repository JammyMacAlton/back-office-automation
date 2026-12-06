# Command Center Spec (Claude implement guide)

Primary guide for implementing the shared Command Center UI in this hub.

## Goal

One shared control panel that can start, stop, and monitor any registered bot under `bots/`. Bots stay separate projects. Do **not** open each bot’s own `gui.py` from Command Center — talk only to each bot’s `adapter.py`.

Desktop `Command Center.exe` is reference-only (no source).

**Implementation note (post-phase-1 decision):** built with `pywebview`
(an embedded OS web view: `command_center/ui/index.html` +
`command_center/app.py`'s `Api` class as the JS↔Python bridge), not
customtkinter as originally sketched below. The chosen UI direction —
glass panels, glow, flowing node-graph connectors, a sliding drawer — is
CSS/SVG; Tkinter can't reproduce it. Everything else in this spec
(registry, adapters, job_manager, one-job-at-a-time) is unchanged.

## Read first

1. [BOT_PLUGIN_CONTRACT.md](BOT_PLUGIN_CONTRACT.md) — adapter + manifest rules (required)
2. `FUTURE_AI_CONTROL.md` (internal design note, not included) — do **not** implement yet; design for it
3. Hub [`bots.json`](../bots.json) — discovery / enable / order
4. Skeleton under [`command_center/`](../command_center/) — fill in `# CLAUDE: implement` markers

## Layout

```
New UI for Bot Test/
  command_center/          ← you implement this
  bots/                    ← each bot is a folder with bot_manifest.json + adapter.py
  bots.json
  Launch Command Center.bat
  docs/                    ← this spec
```

Root-level essentials: `Launch Command Center.bat`, `README.md`, `bots/`, `command_center/`, `bots.json`, `docs/`. Build/dist/legacy/archive under `_internal/`. Command Center runs bots from `bots/` only.

## Modules to implement

| File | Responsibility |
|------|----------------|
| `command_center/app.py` | CTk main window; wire UI ↔ registry ↔ job_manager |
| `command_center/registry.py` | Load `bots.json`, read each `bot_manifest.json`, import adapter |
| `command_center/job_manager.py` | One active job at a time; start/stop/status; fan-in events |
| `command_center/ui/` | Bot rail, run panel, live log/status, output shortcuts |

## UI requirements (phase 1)

1. **Bot rail** — list enabled bots (name, badge, color from manifest)
2. **Run panel** — fields from selected bot’s `inputs` (CSV picker, worker count, etc.)
3. **Controls** — Start / Stop
4. **Live status** — job state, counters, scrolling log from adapter events
5. **Outputs** — after done, show/open paths from manifest `outputs`

## Concurrency

Phase 1: **one active job at a time**. Reject Start if a job is running.

## Launch

`Launch Command Center.bat` already targets `command_center/app.py`. Keep that entry point.

## Adapters for the two seed bots

Implement real adapters (not stubs) for:

- `bots/CRMPC2 Payment Source Match/adapter.py` → same pattern against that bot’s `source/worker.py`

Do **not** merge the two codebases. Do **not** rewrite scrape logic — only orchestrate it.

## Adding a future bot (no CC code changes if registry-driven)

1. Copy `bots/_template/` → `bots/<New Bot Name>/`
2. Add bot source
3. Fill `bot_manifest.json`
4. Implement `adapter.py` per contract
5. Append to hub `bots.json`

## Guardrails

- Never import bot `gui.py` from Command Center
- Never commit `config.txt`, scrape outputs, or API keys
- Do not reverse-engineer Desktop `Command Center.exe`
- Do not implement AI/API control in this phase
