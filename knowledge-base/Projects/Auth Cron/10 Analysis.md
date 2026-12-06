---
tags:
  - project
  - bot
  - analysis
  - auth-cron
---
# 10 Analysis — Auth Cron

> **Fleet map:** [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09]] · **Raw I/O:** [[03 Input Output]]

## A. Data this bot can collect (day-to-day)

### Systems touched

PrivateCompany1 CRM — Payment authorization (Credit Card or Paper Check).

### Input keys (CSV)

Quote ID, Policy No, Amount

### Drawer parameters (not in CSV)

| Key | Options |
|-----|---------|
| payment_type | Down Payment, Finance Payment, Cancel Refund, Down Payment Refund, Finance Payment Refund, Miscellaneous Charge, Adjustment Refund |
| method_source | Credit Card, Paper Check |

### Runtime harvest

Payments grid cols 5–10, **`available_methods`** list, duplicate/skip logic, authorize dialog outcome.

### Related bots

- [[Projects/Apply to PrivateCompany1/10 Analysis|Apply to PrivateCompany1]] — post after auth
- [[Projects/PrivateCompany1 Bring Inhouse/10 Analysis|Bring Inhouse]] — schedule after finance setup
- [[Projects/Remove Processed Payments Bot/10 Analysis|Clark Kent]] — CK-3 card update path

---

## B. Output analysis (Excel / COMPLETE CSV)

### Primary output

`{input}_COMPLETE_AUTH.csv`

### Key columns

worker_id, quote_id, policy_no, amount, payment_type, method_source, **available_methods**, status, message, timestamp

### Status values

| status | Meaning |
|--------|---------|
| processed | Authorized / CRM Processed |
| declined | CRM declined |
| duplicate | Same-day Processed non-refund exists |
| skipped | Declined today, recent processed/refund, or method unavailable |
| auth_error | Dialog/authorize failure |
| error | Unexpected |

### How to analyze

- Pivot status + payment_type for auth success rate
- Parse `available_methods` for method-not-on-file patterns
- Filter duplicate vs skipped for rework rules
- Join amount to Apply to PrivateCompany1 posted amounts on same QuoteId

---

## C. Twilio (and email) outputs

**Title:** `Auth Cron Run Complete` — standard stats from summarize_results.

**Email (QoL-N4):** Module exists — COMPLETE attachment when enabled.

---

## D. Maximize collection (recommendations only)

| Field | Where seen | Suggested use |
|-------|------------|---------------|
| Grid payment rows 5–10 | Payments tab | Extra COMPLETE columns per matched row |
| Auth confirmation number | Dialog | Reference id in message column |
| dynamic_pause settle time | Worker metrics | Ops timing analysis (not business data) |

---

## Links

- [[00 Overview]] · [[03 Input Output]] · [[09 Quality of Life]]
