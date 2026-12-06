---
tags:
  - project
  - command-center
  - ui
---
# 02 UI Wireframe — Command Center Hub

## Header

```text
Command Center · N bots · idle/running
[RAM n% · CPU n% · Chrome x MB · driver y MB]  ← #cc-ram
[ Search… ]  [ Graph | List ]  [ ? ]
```

## Drawer

- About (README)
- Config / worker RAM warnings + live `#dr-ram` strip
- CSV browse + template
- Workers 1–12, step delay, headless
- Manual vs RAM Efficiency (capability `ram_efficiency_workers`)
- Twilio + Email toggles
- Start / Stop · live counters · feed

Poll: `Api.get_memory_stats` every ~1s.

## `#dr-ram` visibility (E: `index.html`)

Shown when **either**:
- A job is running, **or**
- Chrome/chromedriver processes exist (even when idle)

## Results panel (`results_ui` from manifest)

Per-bot `bot_manifest.json` can define:
- **`columns`** — live results table headers
- **`counter_order`** — drawer stat chips
- **`results_hint`** — helper text above results (e.g. Clark Kent: *use Scheduled tab for CK-5*)
- **`tabs`** — filter DSL: `{ key, op: startsWith|in, value }`

Examples: [[Projects/Remove Processed Payments Bot/02 UI Wireframe|Clark Kent tabs]], [[Projects/Apply to PrivateCompany1/02 UI Wireframe|Apply to PrivateCompany1 columns]].
