---
tags:
  - project
  - bot
  - ui
  - new-conversion-bot
---
# 02 UI Wireframe — NEW CONVERSION BOT

## Command Center drawer

```text
┌─ DRAWER ─────────────────────────────────────┐
│  NEW CONVERSION BOT                                      │
│  PrivateCompany2 Combined Conversion 8.10 — Auto / Home / Mixed policy conversion                   │
│  [config warn if missing]                    │
│  CSV [Browse] [Use template]                 │
│  Workers 1–12 · Step delay · Headless        │
│  Manual | RAM Efficiency (if capability)     │
│  [ ] Text results via Twilio                 │
│  [ Start Run ]  [ Stop ]                     │
└──────────────────────────────────────────────┘
```

Standalone: `run_bot.bat` or `source/gui.py` for solo tests. Command Center uses **adapter only**.

See [[Projects/Command Center Hub/02 UI Wireframe|Hub UI Wireframe]].

## Code-backed details

```
│  Low-resource Chrome (low_resource — optional, hub job flag)             │
│  Note: No email toggle in hub — SMS only                                 │
```

## E: manifest results_ui

| Key | Label |
|-----|-------|
| `name` | Name |
| `status` | Status |
| `error_message` | Message |

**Counter order:** Total, Attempted, Remaining, Success, Failed, VIN Exists, Workers

**Error statuses:** `['FAIL', 'Failed', 'failed', 'error']`

**ID label:** Name
