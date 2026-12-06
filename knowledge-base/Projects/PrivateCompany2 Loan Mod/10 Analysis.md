---
tags:
  - project
  - bot
  - analysis
  - privatecompany2-loan-mod
---
# 10 Analysis — PrivateCompany2 Loan Mod

> **Fleet map:** [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09]] · **Raw I/O:** [[03 Input Output]]

## A. Data this bot can collect (day-to-day)

### Systems touched

PrivateCompany2 — applies loan-mod discount as payment.

### Input keys

`Loan Id`, `Amount` — duplicate Loan Id rows deduped (first wins).

### Runtime harvest

Payment apply result, escalation when amount > limits (`DISCOUNT_AMOUNT_LIMIT`, `ESCALATION_AMOUNT_LIMIT` - cap limited prices).

### Worker sidecar

`source/runs/{stamp}/input_snapshot.csv`, prior COMPLETE archived.

### Related bots

- [[Projects/PrivateCompany2 Collection Cron/10 Analysis|Collection Cron]] — standard collection vs mod discount

---

## B. Output analysis (Excel / COMPLETE CSV)

### Primary output

`{input}_COMPLETE_LOANMOD.csv`

### Key columns

loan_id, amount, status, message, worker_id, processed_at

### How to analyze

- Sum `amount` where status = success → mod dollars applied
- Flag amounts near the cap limited prices for escalation review
- Dedup input before run — second row for same Loan Id never processed

---

## C. Twilio (and email) outputs

**Title:** `PrivateCompany2 Loan Mod Run Complete` — standard stats.

**Email (QoL-N4):** COMPLETE attachment when enabled.

---

## D. Maximize collection (recommendations only)

| Field | Where seen | Suggested use |
|-------|------------|---------------|
| Account balance before mod | PrivateCompany2 loan page | Context for mod sizing |
| Escalation flag | payment_core | Explicit COMPLETE column |

---

## Links

- [[00 Overview]] · [[03 Input Output]] · [[09 Quality of Life]]
