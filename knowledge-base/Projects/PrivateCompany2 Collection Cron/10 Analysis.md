---
tags:
  - project
  - bot
  - analysis
  - privatecompany2-collection-cron
---
# 10 Analysis — PrivateCompany2 Collection Cron

> **Fleet map:** [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09]] · **Raw I/O:** [[03 Input Output]]

## A. Data this bot can collect (day-to-day)

### Systems touched

PrivateCompany2 — submits collection payments per loan.

### Input keys

`Loan Id`, `Amount`

### Runtime harvest

Full payment decline taxonomy, captured vs attempted dollars at run level.

### Dollar rollups

| Key | Meaning |
|-----|---------|
| captured_amount | Sum successfully captured |
| total_amount | Sum attempted |

### Related bots

- [[Projects/PrivateCompany2 Loan Mod/10 Analysis|Loan Mod]] — discount vs collection on same loan

---

## B. Output analysis (Excel / COMPLETE CSV)

### Primary output

`{input}_COMPLETE_COLLECTION.csv`

### Status values (11 types)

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

### How to analyze

- Pivot status → decline reason mix
- Sum amount where status = success vs total input amounts
- Filter expired_card + insufficient_funds for rework lists
- Compare COMPLETE totals to SMS `captured_amount` / `total_amount`

---

## C. Twilio (and email) outputs

**Rich SMS** — includes **captured_amount** and **total_amount** in finish stats (dollar rollups).

**Email (QoL-N4):** COMPLETE attachment when enabled.

---

## D. Maximize collection (recommendations only)

| Field | Where seen | Suggested use |
|-------|------------|---------------|
| PrivateCompany2 account balance | Loan page during pay | Not in COMPLETE |
| Processor decline code | Payment dialog | Finer grain than status enum |
| Retry count same day | PrivateCompany2 history | Duplicate attempt detection |

---

## Links

- [[00 Overview]] · [[03 Input Output]] · [[09 Quality of Life]]
