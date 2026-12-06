---
tags:
  - project
  - bot
  - ui
  - privatecompany2-loan-mod
---
# 02 UI Wireframe — PrivateCompany2 Loan Mod

## Command Center drawer

```text
┌─ DRAWER ─────────────────────────────────────┐
│  PrivateCompany2 Loan Mod                                      │
│  Apply loan-modification discounts as payments from Loan Id + Amount CS                   │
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

**Counter order:** Total, Attempted, Remaining, Workers, Workers Max, Applied, Already Applied, No First Payment, Escalation, Errors

**Error statuses:** `['error', 'failure', 'failed']`

**ID label:** Loan ID
