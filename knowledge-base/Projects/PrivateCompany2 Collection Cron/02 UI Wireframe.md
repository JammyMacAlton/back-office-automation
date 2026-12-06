---
tags:
  - project
  - bot
  - ui
  - privatecompany2-collection-cron
---
# 02 UI Wireframe — PrivateCompany2 Collection Cron

## Command Center drawer

```text
┌─ DRAWER ─────────────────────────────────────┐
│  PrivateCompany2 Collection Cron                                      │
│  Submit PrivateCompany2 collection payments from Loan Id + Amount CSV.                   │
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
│  [ ] Email results CSV (send_email)                                      │
```

## E: manifest results_ui

| Key | Label |
|-----|-------|
| `loan_id` | Loan ID |
| `amount` | Amount |
| `status` | Status |
| `message` | Message |
| `worker_id` | Worker |
| `processed_at` | Time |

**Counter order:** Total, Attempted, Remaining, Workers, Workers Max, Captured, Already Paid, Already Attempted, Declined, Expired, Insufficient, Escalation, Errors

**Error statuses:** `['error', 'declined', 'expired_card', 'insufficient_funds']`

**ID label:** Loan ID
