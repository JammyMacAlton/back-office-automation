---
tags:
  - project
  - bot
  - io
  - privatecompany2-collection-cron
---
# 03 Input Output — PrivateCompany2 Collection Cron

## Input

`Loan Id`, `Amount`

Template: `bots/PrivateCompany2 Collection Cron/input_template.csv` (or xlsx where noted)

## Output

`{input}_COMPLETE_COLLECTION.csv`

QoL-01: filename-only COMPLETE marker — CSV columns unchanged from input where applicable.

## Code-backed details

## Result statuses (full set)

| status | UI label |
|--------|----------|
| success | Captured |
| declined | Declined |
| expired_card | Expired |
| insufficient_funds | Insufficient |
| invalid_card | Invalid Card |
| escalation_account | Escalation |
| already_paid | Already Paid |
| already_attempted | Already Attempted |
| error | Error |
| other | Other |
| pending | Pending |

## Summaries

`summarize_results()` also returns `captured_amount` and `total_amount` (used in hub finish message).
