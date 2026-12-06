---
tags:
  - project
  - bot
  - io
  - auth-cron
---
# 03 Input Output — Auth Cron

## Input

Quote ID, Policy No, Amount + drawer: Payment Type, Method Source

Template: `bots/Auth Cron/input_template.csv` (or xlsx where noted)

## Output

`{input}_COMPLETE_AUTH.csv`

QoL-01: filename-only COMPLETE marker — CSV columns unchanged from input where applicable.

## Code-backed details

## Drawer parameters (not in CSV)

| Key | Default | Options |
|-----|---------|---------|
| payment_type | Finance Payment | Down Payment, Finance Payment, Cancel Refund, Down Payment Refund, Finance Payment Refund, Miscellaneous Charge, Adjustment Refund |
| method_source | Credit Card | Credit Card, Paper Check |

## Output statuses

| status | Meaning |
|--------|---------|
| processed | Authorized / CRM shows Processed |
| declined | CRM declined |
| duplicate | Same-day Processed non-refund already on file |
| skipped | Declined today, recent processed, recent refund, or method unavailable |
| auth_error | Dialog/authorize failure |
| error | Unexpected failure |

## Output columns

worker_id, quote_id, policy_no, amount, payment_type, method_source, available_methods, status, message, timestamp
