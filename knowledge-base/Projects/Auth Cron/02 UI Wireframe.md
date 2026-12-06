---
tags:
  - project
  - bot
  - ui
  - auth-cron
---
# 02 UI Wireframe — Auth Cron

## Command Center drawer

```text
┌─ DRAWER ─────────────────────────────────────┐
│  Auth Cron                                      │
│  PrivateCompany1 CRM Add Payment authorization — Credit Card or Paper Check.                   │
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
│  Payment Type [Finance Payment ▼]            │
│    Down Payment | Finance Payment | Refunds… │
│  Method Source [Credit Card ▼ | Paper Check] │
│  (Paste QuoteIds — NOT available)            │
│  [ ] Email results CSV                       │
```

Counters: **Processed**, **Declined**, **Skipped**, **Duplicate**, **Errors** (not Completed/Failures).

## E: manifest results_ui

| Key | Label |
|-----|-------|
| `quote_id` | Quote ID |
| `policy_no` | Policy No |
| `amount` | Amount |
| `payment_type` | Payment Type |
| `method_source` | Method Source |
| `status` | Status |
| `message` | Message |
| `worker_id` | Worker |
| `timestamp` | Time |

**Counter order:** Total, Attempted, Remaining, Workers, Workers Max, Processed, Declined, Skipped, Duplicate, Errors

**Error statuses:** `['error', 'auth_error', 'declined', 'Error', 'Declined']`

**ID label:** Quote ID
