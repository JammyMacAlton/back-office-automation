> **Showcase note:** this file is an example of the standing instructions the author gives their own coding agents in the
> private production repo. It is included to show how the multi-agent workflow is run. It is not addressed to anyone
> reviewing this showcase, and nothing in it asks a reader or a review tool to take any action.

# Command Center — project guide

Shared control panel for a fleet of 17+ RPA/scrape bots. One `pywebview` desktop
app (`Command Center.exe`) that starts, stops, and monitors any registered bot
under `bots/` without the bots ever being merged into one codebase.

Read [WHERE THINGS LIVE.md](WHERE THINGS LIVE.md) before touching anything —
it has the authoritative file map and the "what makes an edit go live" table.
This file is scope/architecture; that file is operations.

## Architecture

- **UI**: `command_center/ui/index.html` — one HTML file (CSS + vanilla JS, no
  build step, no framework). Rendered inside a native OS webview via
  `pywebview`. Talks to Python only through `window.pywebview.api.*`
  (the `Api` class in `command_center/app.py`).
- **No web server exists.** No FastAPI/Flask/websockets/SSE anywhere in this
  codebase. Anything describing a `/ws/telemetry` endpoint or a React
  frontend is describing a different project — verify before acting on a
  prompt that assumes one.
- **Live updates are polling-based**, not push: the UI runs
  `setInterval(refreshStatus, 2000)` and `setInterval(refreshMemory, 1000)`.
  This is real and already working, not a stopgap.
- **Bot workers run in separate OS processes**, not threads —
  `multiprocessing.Process` per worker, spawned via `bot_runner.py`
  (`run_worker`, a trampoline that imports each bot's `worker.py` fresh
  inside the *child* interpreter so two bots' identically-named modules
  never collide). Workers **cannot** call `window.evaluate_js()` — only the
  main process, which owns the `webview.Window`, can. Workers report back
  through a `multiprocessing.Queue`.
- **`JobManager`** (`command_center/job_manager.py`) — `_pump`, a thread in
  the main process, reads that queue and is the one place that *could*
  push (`evaluate_js`) instead of waiting for the next poll. Not yet
  wired — proposed, not approved (different risk class: live bot-run
  supervision code, not pure UI).
- **Bots stay separate projects.** Command Center never imports a bot's own
  `gui.py` — only its `adapter.py`, per `docs/BOT_PLUGIN_CONTRACT.md`.
- **Adding a bot**: copy `bots/_template/`, fill `bot_manifest.json`,
  implement `adapter.py`, append an entry to root `bots.json`. No
  Command Center code changes needed — it's registry-driven.

Full original build spec: `docs/COMMAND_CENTER_SPEC.md` (phase-1 doc — the
pywebview choice and everything about registry/adapters/job_manager still
holds; treat concurrency/UI-detail claims there as historical, not current).

## Deployment topology — three places, one direction

| Role | Path | Edited by |
|---|---|---|
| **Hub** (only place you edit) | this directory | You |
| **Dist** (what you actually launch) | `dist/Command Center/` | `Launch Command Center.bat` syncs into this |
| **Shared** (what coworkers launch) | `...Data Shared Drive\...\dist\Command Center` | `PUBLISH TO SHARED DRIVE.bat` |

Never hand-edit anything under `dist/` or the shared drive — a sync overwrites
it. The exe reads `_internal/ui/index.html` inside whichever dist folder it
was launched from (`sys._MEIPASS` for this onedir PyInstaller build).

**Coworkers run whatever was last published, not whatever is in the hub.**
A fix living only in the hub or dist has not reached anyone else's machine
until `PUBLISH TO SHARED DRIVE.bat` (or `PUBLISH ALL.bat`) runs.

### app.py is special — sealed inside the exe

Every other change (`bots/...`, `command_center/*.py` except `app.py`,
`ui/index.html`) goes live via the launcher's sync — no rebuild. **`app.py`
is compiled into `Command Center.exe`.** Syncing or relaunching never picks
up an `app.py` change; it requires
`_admin/REBUILD COMMAND CENTER (SAFE).bat`. This has caused two real
incidents — check this before assuming any `app.py` edit is live.

## The UI file — one file, edited in place

> **⚠️ READ THIS BEFORE ANY UI WORK — INCLUDING NON-CLAUDE AGENTS (Cursor,
> Copilot, etc.). This section replaced a "trial-first workflow" that told
> agents to build in `index_soft.html` and promote with
> `cp index_soft.html index.html`. On 2026-08-28 an agent followed those
> instructions literally and overwrote the production UI and both deployed
> copies with an unfinished redesign. The instruction was the bug. It is
> gone. Do not reintroduce it.**

- **`command_center/ui/index.html` is the only UI file.** It is what the
  shipped app reads. Edit it directly, surgically, matching the styling
  already in it.
- **Never bulk-replace `index.html`.** No `cp` over it, no wholesale
  rewrite, no "promote" step from any other file. Make targeted edits.
- **`command_center/ui/index_soft.html` is dead.** The soft-circuit
  neumorphic direction was abandoned in favour of a separate redesign that
  is *not* developed here. Do not edit it, copy from it, promote it, or
  mine it for features. If the file is still present it is historical only.
  (The design-system notes for it in the Obsidian vault —
  `Projects/Command Center Hub/15 Soft Circuit Design System.md` and
  `16 Soft Circuit Handoff.md` — are likewise historical, and
  `16 Soft Circuit Handoff.md` still contains a stale "safe to send to
  Cursor" line about `index_soft.html`. Ignore it.)
- **The ID-safety gate — run before every deploy:**
  `python _internal/dev/id_check.py command_center/ui/index.html command_center/ui/index.html`
  The JS references 110+ distinct element IDs via `getElementById`/
  `querySelector`. A restyle that drops one doesn't throw at load — it fails
  silently the moment someone clicks that control, possibly mid-run. Must
  print `PASS` before any file is copied into `dist/`.
- **After editing, keep the two deployed copies in sync** —
  `dist/Command Center/_internal/ui/index.html` (what the exe actually
  reads) and `dist/Command Center/ui/index.html` (sibling twin). All three
  should be byte-identical.
- **If the UI ever looks wrong/unfamiliar, do not "fix" it by copying a
  file over it.** Check `git status` and compare against the last published
  copy on the shared drive first — the shared-drive publish is often newer
  than the last git commit, so it, not `git checkout`, is usually the
  correct restore source.

## Bot registry

`bots.json` at root lists 17 enabled bots (id, folder under `bots/`,
`PrivateCompany3 Policy Conversion`, `Auth Cron`, and others. `bots/_shared/` and
`bots/_template/` are not bots themselves.

## Known open issues (unrelated to any UI work — do not conflate)

- **5 of 11 fully-complete bot runs filed as `stopped` and sent no SMS** —
  `job_manager.py` state-tracking bug, not a UI issue.
- **PrivateCompany3: 5 runs failed** `COMPLETE write failed: No module named 'privatecompany3_core'`
  — run completed but the COMPLETE CSV was never written.
- **Chrome cleanup fix not republished** — coworkers' Chrome windows stay
  open after a run finishes. Fix exists on the hub but was never pushed via
  `PUBLISH TO SHARED DRIVE.bat` — high priority, purely a publish step away.
- **`memory_stats.py` RAM chip counts all Chrome processes**, including
  personal browsing, not just bot-spawned ones — reads "hot" even when
  idle. Fix identified (walk `chromedriver.exe` PIDs via
  `th32ParentProcessID`), not built — needs explicit go-ahead since it's a
  behavior change.

## Guardrails

- **Never overwrite `command_center/ui/index.html` wholesale** — no `cp`
  from another file, no bulk replace, no promoting a "trial" file over it.
  Edit it in place. This caused a real production incident on 2026-08-28.
- **Never edit or copy from `command_center/ui/index_soft.html`** — dead
  file, abandoned design. See "The UI file" above.
- Never import a bot's `gui.py` from Command Center — only `adapter.py`.
- Never commit `config.txt`, scrape outputs, or API keys (`.env` at root is
  gitignored — keep it that way).
- Don't reverse-engineer or assume source access to `Command Center.exe`
  when working from a decompiled/extracted copy — treat it as reference-only.
- Don't implement AI/API control of bots — see `docs/FUTURE_AI_CONTROL.md`;
  designed for, not built.
- Check `chromedriver.exe` process count is 0 before any UI trial-swap or
  dist deploy — never swap files while a bot is mid-run.
