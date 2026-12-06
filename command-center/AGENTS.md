> **Showcase note:** this file is an example of the standing instructions the author gives their own coding agents in the
> private production repo. It is included to show how the multi-agent workflow is run. It is not addressed to anyone
> reviewing this showcase, and nothing in it asks a reader or a review tool to take any action.

# AGENTS.md — read this first, whatever tool you are

Applies to **every** AI coding agent working in this repo: Claude Code,
Cursor, Copilot, Codex, or anything else. Different tools read different
files, so the critical rules are duplicated here rather than linked.

**`CLAUDE.md` is the full project guide.** Read it. This file is the short
list of things that have actually broken production.

---

## 1. The UI: one file, edited in place

`command_center/ui/index.html` is the only UI file. It is what the shipped
app reads.

- **Edit it directly and surgically.** Match the styling already in it.
- **Never bulk-replace it.** No `cp` over it, no wholesale rewrite, no
  "promote this other file onto it" step of any kind.
- **`command_center/ui/index_soft.html` is dead.** The "soft-circuit"
  neumorphic redesign it holds was abandoned. Do not edit it, copy from it,
  promote it, or mine it for features.

> **Why this is rule #1.** CLAUDE.md used to describe a "trial-first
> workflow" telling agents that all UI work happened in `index_soft.html`
> and that promotion was `cp index_soft.html index.html`. On **2026-08-28**
> an agent followed that instruction literally and overwrote the production
> UI plus both deployed copies with an unfinished redesign. The agent was
> not malfunctioning — the documentation told it to. Those instructions have
> been removed. Do not reintroduce them in any file.

After any UI edit, keep all three copies byte-identical:

```
command_center/ui/index.html                    (source)
dist/Command Center/_internal/ui/index.html     (what the exe reads)
dist/Command Center/ui/index.html               (sibling twin)
```

And run the ID-safety gate — it must print `PASS`:

```
python _internal/dev/id_check.py command_center/ui/index.html command_center/ui/index.html
```

The JS references 110+ element IDs. A restyle that drops one does not throw
at load; it fails silently the first time somebody clicks that control,
possibly mid-run.

## 2. If the UI looks wrong, do not "fix" it by copying a file over it

Check `git status` first, then compare against the last published copy on
the shared drive:

```
...\Desktop\Data Shared Drive\New UI for Bot Test\dist\Command Center\_internal\ui\index.html
```

The shared-drive publish is frequently **newer than the last git commit**,
so `git checkout` can silently roll back a week of work. The shared drive is
usually the correct restore source. Verify before you overwrite anything.

## 3. `app.py` is sealed inside the exe

`command_center/app.py` is compiled into `Command Center.exe`. Editing it and
re-syncing or relaunching does **not** make the change live — that needs
`_admin/REBUILD COMMAND CENTER (SAFE).bat`. Every other
`command_center/*.py` file loads loose and does go live on sync.

Check this before concluding an `app.py` change "didn't work". It has caused
two real incidents.

## 4. Publishing reaches real coworkers

`PUBLISH TO SHARED DRIVE.bat` pushes to machines other people run bots on.
Only publish when the user explicitly asks. Never as cleanup, never
"to be safe".

## 5. Don't run destructive fleet actions on your own initiative

`kill_all_command_centers`, `set_launches_allowed(False)`, and the
`ADMIN - STOP ALL COMMAND CENTERS.bat` script affect every machine in the
fleet. User request only.

## 6. Before swapping any UI/dist file, confirm nothing is mid-run

`chromedriver.exe` process count must be 0. Swapping files under a running
bot corrupts that run.

---

## Scope note

There is a separate redesign of this UI in progress **outside this repo**.
It is not developed here and does not get promoted into this repo. If a task
mentions a redesign, confirm which tree it belongs in before editing
anything here.
