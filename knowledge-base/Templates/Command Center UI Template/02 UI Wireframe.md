---
tags:
  - template
  - ui
  - command-center
---
# 02 UI Wireframe — Command Center Template

> **Filled example:** [[Projects/Command Center Hub/02 UI Wireframe|Command Center Hub (live doc)]]  
> Use when documenting hub-wide behavior or onboarding new bot drawer fields.

## Shell layout

```text
┌─ HEADER ─────────────────────────────────────────────────────┐
│ Command Center · {N} bots · {idle|running}                   │
│ [#cc-ram] RAM n% · CPU n% · Chrome x MB · driver y MB        │
│ [ Search… ]  [ Graph | List ]  [ ? ]                         │
├─ MAIN ───────────────────────────────────────────────────────┤
│  Graph view: nodes by manifest.category zones                │
│  List view: bot cards (badge, name, description)             │
├─ DRAWER (per bot) ───────────────────────────────────────────┤
│  About · config warnings · #dr-ram strip                     │
│  Input browse + Use template                                 │
│  Bot-specific drawer inputs (from manifest inputs)           │
│  Workers · step delay · headless · Manual|RAM Efficiency     │
│  [ ] Twilio  [ ] Email                                       │
│  Live counters · results table · log feed                    │
│  [ Start Run ]  [ Stop ]                                     │
└──────────────────────────────────────────────────────────────┘
```

## Zones (`manifest.category`)

| Zone | Typical bots |
|------|--------------|
| PrivateCompany1 Conversion Tasks | Bring Inhouse, Cancellation, Auth, Clark Kent, Remove Unprocessed |
| PrivateCompany3 Bots | PrivateCompany3 Policy Conversion, New Sale Conversions |

## Header telemetry (`#cc-ram`)

- Poll: `Api.get_memory_stats()` every ~**1s**
- Shows: `cpu_percent`, Chrome process MB/count, chromedriver MB/count
- Bridge: `command_center/app.py` → `memory_stats.py`

## Drawer RAM strip (`#dr-ram`)

Visible when **either**:
- A job is **running**, or
- Chrome/chromedriver processes exist (even when idle)

## Dynamic drawer inputs

Driven by `bot_manifest.json` → `inputs[]` — do not hardcode per bot in hub JS when avoidable.

Common keys:

| key | type | Notes |
|-----|------|-------|
| `csv_path` | file | `.csv` / `.xlsx` from `accept` |
| `worker_count` | int | 1–12, default from manifest |
| `[OPTIONAL]` | select | Auth: `payment_type`, `method_source` |

## Fleet toggles (job dict)

| Toggle | Job key | Default |
|--------|---------|---------|
| Twilio SMS | `send_sms` | true |
| Email CSV | `send_email` | true when `[email] enabled` |
| RAM mode | `worker_mode` | `manual` \| `ram_efficiency` |
| Headless | `headless` | false |
| Step delay | `step_delay` | bot-specific (0 or 1.5) |

## Results panel (`bot_manifest.results_ui`)

| Field | Purpose |
|-------|---------|
| `columns[]` | Live results table: `{ key, label }` |
| `counter_order[]` | Drawer stat chip labels + order |
| `id_label` / `id_keys[]` | Primary row identifier column |
| `error_statuses[]` | Which statuses highlight as errors |
| `results_hint` | Helper text above table (Clark Kent example) |
| `tabs[]` | Filter DSL: `{ id, label, filter: { key, op, value } }` |

### Tab filter operators

| op | Meaning |
|----|---------|
| `startsWith` | Field value starts with string |
| `in` | Field value in array (e.g. error statuses) |

## Output reveal

`user_prefs.resolve_latest_complete_output()` — when opening results, find newest sibling `*_COMPLETE_*.csv` if Excel locked the primary path.

## Hub rules

- **One active job** hub-wide at a time
- Adapters **never** import bot `gui.py`
- Stop → `force_stop()` (Process: terminate/kill; Threads: cooperative)

## Bot drawer template

For per-bot drawer detail, start from [[Templates/Bot Wireframe Template/02 UI Wireframe|Bot Wireframe Template 02]].
