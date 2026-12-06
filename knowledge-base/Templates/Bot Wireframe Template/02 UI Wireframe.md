---
tags:
  - template
  - bot
  - ui
---
# 02 UI Wireframe — {Bot Display Name}

> **Template note:** Clark Kent–grade drawer superset. Remove `[OPTIONAL]` blocks for minimal bots.  
> **Example:** [[Projects/Remove Processed Payments Bot/02 UI Wireframe|Clark Kent drawer]]  
> **Hub shell:** [[Projects/Command Center Hub/02 UI Wireframe]]

## Command Center drawer

```text
┌─ DRAWER ─────────────────────────────────────┐
│  {Hub card name from manifest}               │
│  {One-line description from manifest}        │
│  [config warn if Config.txt / .env missing]  │
│  Input [Browse] [Use template]  (.csv / .xlsx)│
│  [OPTIONAL: Paste QuoteIds textarea]         │
│  [OPTIONAL: Payment Type ▼] [Method Source ▼]│
│  [OPTIONAL: Low-resource Chrome checkbox]      │
│  Workers 1–12 (default {N}) · Step delay     │
│  [ ] Headless                                │
│  Manual | RAM Efficiency                     │
│  [ ] Text results via Twilio (send_sms)      │
│  [ ] Email results CSV (send_email)          │
│  LIVE COUNTERS: {from manifest counter_order}│
│  [ Start Run ]  [ Stop → force_stop ]        │
└──────────────────────────────────────────────┘
```

## Live counters

Copy from `bot_manifest.json` → `results_ui.counter_order`. Map adapter `_counters()` / `summarize_results()` to each label.

Example (Clark Kent): Total · Attempted · Remaining · Workers · Workers Max · Scheduled · Schedule terms · Schedule skipped · Removed · Skipped · Errors

## `[OPTIONAL]` Results tabs (hub)

When manifest defines `results_ui.tabs`:

| Tab id | Label | Filter |
|--------|-------|--------|
| `all` | All | — |
| `{id}` | {Label} | `{key}` `{startsWith\|in}` `{value}` |

Example (Clark Kent): **Scheduled** — `ck5_outcome` startsWith `done`

## `[OPTIONAL]` results_hint

Manifest string shown above live results table:

> {e.g. Live Quote ID outcomes — use Scheduled to confirm CK-5 payments were applied.}

## E: manifest results_ui (fill from `bot_manifest.json`)

| Key | Label |
|-----|-------|
| `{column.key}` | {column.label} |
| … | … |

**Counter order:** {comma-separated list}

**Error statuses:** `{error_statuses array}`

**ID label:** {id_label} · **id_keys:** `{id_keys}`

## Standalone vs hub

| Mode | Entry |
|------|-------|
| Command Center | **adapter only** — never loads `source/gui.py` |
| Standalone | `{RUN_GUI.bat \| run_bot.bat \| .exe}` → `{gui.py path}` |

Delete standalone row if bot is hub-only (e.g. Apply to PrivateCompany1).

## `[OPTIONAL]` Hub Results panel columns

Live row streaming in `#dr-results-wrap`. Column order from manifest `results_ui.columns`.

See also: [[Projects/Apply to PrivateCompany1/02 UI Wireframe|Apply to PrivateCompany1 results_ui]] (dollar counters + row detail SMS).
