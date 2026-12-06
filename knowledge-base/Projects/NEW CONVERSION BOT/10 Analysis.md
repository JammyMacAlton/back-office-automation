---
tags:
  - project
  - bot
  - analysis
  - new-conversion-bot
---
# 10 Analysis — NEW CONVERSION BOT

> **Fleet map:** [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09]] · **Raw I/O:** [[03 Input Output]]

## A. Data this bot can collect (day-to-day)

### Systems touched

PrivateCompany2 portal — creates Auto / Home / Mixed warranty quotes from CSV.

### Input keys

**Auto:** customer, address, VIN, Mileage, Unit Type, Protection, Term, Cost, Payment Day, card, Email, Cell Phone  
**Home:** property fields + customer/contact/payment  
**Mixed:** `Policy Type` = Auto | Home + both column sets

### Runtime harvest

Quote creation success/fail, error_type (incl. **VIN Exists**), email used, notes, worker thread id.

### Related bots

- [[Projects/PrivateCompany1 New Sale Conversions/10 Analysis|New Sale Conversions]] — PrivateCompany1-side resell path
- [[Projects/PrivateCompany3 Policy Conversion/10 Analysis|PrivateCompany3 Conversion]] — finance program on existing PrivateCompany1 policy

---

## B. Output analysis (Excel / COMPLETE CSV)

### Primary outputs

| File | When |
|------|------|
| `{input}_Complete.csv` | Row finished (SUCCESS or FAIL) |
| `{input}_Incomplete.csv` | Partial batch / coverage gaps |

### Key columns

row, quote_id, name, policy_type, policy_number, status, error_type, error_message, timestamp, vin, email_used, notes, worker

### How to analyze

- Pivot `error_type` — **VIN Exists** is live hub counter
- Split Auto vs Home via `policy_type`
- Incomplete file = rows not attempted — re-run queue
- Hub does **not** auto-open COMPLETE (`auto_open_complete=False`)

---

## C. Twilio (and email) outputs

**Title:** `NEW CONVERSION BOT Run Complete` — aggregate Success / Failed / **VIN Exists** stats.

**Email:** Standalone GUI only (`[email]` in config) — **not wired in hub_run**.

---

## D. Maximize collection (recommendations only)

| Field | Where seen | Suggested use |
|-------|------------|---------------|
| PrivateCompany2 quote/loan id on success | Portal after create | Add to COMPLETE for downstream PrivateCompany2 bots |
| Protection/Term selected | Form | Already partially in input — echo on output |
| Home property zeros typed | property_field_value | Track blank vs literal 0 in notes |

---

## Links

- [[00 Overview]] · [[03 Input Output]] · [[09 Quality of Life]]
