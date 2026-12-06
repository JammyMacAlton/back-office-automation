---
tags:
  - template
  - bot
  - overview
---
# 00 Overview — {Bot Display Name}

> **Template note:** Annotated superset modeled on **Clark Kent** (most feature-rich bot). Delete sections marked `[OPTIONAL]` for simpler bots.  
> **Worked example:** [[Projects/Remove Processed Payments Bot/00 Overview|Remove Processed Payments Bot (Clark Kent)]]

> Command Center id: `{bot-id}` · Category: **{Payment Sourcing Tasks | PrivateCompany2 Tasks | PrivateCompany1 Conversion Tasks | PrivateCompany3 Bots}**  
> Code: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\{Bot Folder Name}\`

## Summary

{One sentence: what this bot does in PrivateCompany1 CRM / PrivateCompany2 / both.}

| Field | Value |
|-------|-------|
| Hub card name | {Name} v{version} (e.g. **Clark Kent Bot v1.1.0**) |
| Systems | {PrivateCompany1 CRM / PrivateCompany2 / PrivateCompany3 / multi-system} |
| Adapter | {Custom `BotAdapter` \| `FrameworkBotAdapter` \| `ClarkKentAdapter` \| thread pool} |
| Workers | {Process \| Thread}, default **{N}**, max 12; Manual + RAM Efficiency |
| Input | {CSV / XLSX / both} — {column summary} |
| Output | `{input}_{COMPLETE suffix}.csv` {+ Incomplete variant if applicable} |
| Config | `Config.txt` / `config.txt` — `[login]` {+ `[twilio]` + `[email]`} |

## Manifest (`bot_manifest.json`)

| Field | Value |
|-------|-------|
| id | `{bot-id}` |
| version | {e.g. 1.0.0} |
| badge / color | {e.g. CRM · `#f97316`} |
| tab | `{privatecompany1 \| privatecompany2 \| crmpc2}` |
| capabilities | `{cap1}`, `{cap2}`, … |
| default workers | {N} (min 1, max 12) |
| config_files | {list from manifest} |

## `[OPTIONAL]` Pipeline / step summary

Use when bot has multi-step portal flow (Clark Kent CK-1…CK-5 example):

| Step | Action | Toggle / gate |
|------|--------|---------------|
| 1 | {Open policy / login} | {always / column name} |
| 2 | {Portal action} | {Run_* column or drawer param} |
| … | … | … |

Full detail: [[04 Process Steps]] · column rubric if any: `{RUBRIC.md path}`

## `[OPTIONAL]` Distinction vs related bots

> Example: Clark Kent runs full CK pipeline; **Remove Unprocessed Payments** is standalone single-menu action only.  
> Delete this section if the bot has no close sibling.

| | This bot | Related bot |
|--|----------|-------------|
| id | `{this-id}` | `{other-id}` |
| Scope | {…} | {…} |

## Navigation

- [[Bot Wireframes Index]]
- [[01 Architecture]] · [[02 UI Wireframe]] · [[03 Input Output]]
- [[04 Process Steps]] · [[05 Multi-Worker]] · [[08 Failsafes]] · [[09 Quality of Life]]

## Canonical install (E:)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\{Bot Folder Name}\`  
> Hub root: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\` · Registry: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`

## `[OPTIONAL]` Manifest vs adapter drift

Document when `adapter.py` capabilities or behavior exceed `bot_manifest.json`:

| Source | Capabilities / notes |
|--------|----------------------|
| `bot_manifest.json` | {…} |
| `adapter.py` | {…} |

## Code-backed details

Fill after reading source (do not leave stub in production bot notes):

- {Key behavior from `adapter.py` / core module not in README}
- {Live counter names}
- {Standalone GUI path or "hub-only"}
