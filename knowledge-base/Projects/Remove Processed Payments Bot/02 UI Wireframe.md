---
tags:
  - project
  - bot
  - ui
  - remove-processed-payments-bot
---
# 02 UI Wireframe — Remove Processed Payments Bot

## Command Center drawer

```text
┌─ DRAWER ─────────────────────────────────────┐
│  Remove Processed Payments Bot                                      │
│  Clark Kent — 52-column policy export + Run_* toggles (AW–AZ). ProgramN                   │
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
│  Clark Kent                                  │
│  52-column policy export + Run_* toggles     │
│  CSV or Excel (.xlsx) [Browse] [Use template]│
│  … Twilio + Email toggles …                  │
```

## Results tabs (hub)

- **All** — every row
- **Scheduled** — `ck5_outcome` starts with `done`
- **Not scheduled** — `ck5_outcome` starts with `skipped`
- **Errors** — status in error/failure/failed

## Counters

Scheduled · Schedule terms (e.g. `60 mo ×3`) · Schedule skipped · Removed · Skipped · Errors

## E: manifest results_ui

| Key | Label |
|-----|-------|
| `quote_id` | Quote ID |
| `status` | Status |
| `FinanceFirstPaymentDate` | First pay date |
| `ck2_outcome` | Program |
| `ck4_outcome` | Remove |
| `ck3_outcome` | Card |
| `ck5_outcome` | Schedule |
| `steps_run` | Steps |
| `summary_short` | Summary |
| `worker_id` | Worker |
| `processed_at` | Time |

**Counter order:** Total, Attempted, Remaining, Workers, Workers Max, Scheduled, Schedule terms, Schedule skipped, Removed, Skipped, Errors

**Results hint:** Live Quote ID outcomes — use Scheduled to confirm CK-5 payments were applied.

**Tabs:**
- `all` — All
- `scheduled` — Scheduled (filter `ck5_outcome` startsWith `done`)
- `not_scheduled` — Not scheduled (filter `ck5_outcome` startsWith `skipped`)
- `errors` — Errors (filter `status` in `['error', 'failure', 'failed']`)


**Error statuses:** `['error', 'failure', 'failed']`

**ID label:** Quote ID
