---
tags:
  - project
  - bot
  - analysis
  - remove-processed-payments-bot
---
# 10 Analysis — Remove Processed Payments Bot (Clark Kent)

> **Fleet map:** [[Projects/Command Center Hub/09 Analysis Blueprint|Hub 09]] · **Raw I/O:** [[03 Input Output]]  
> **Excel template:** [[Bots/Clark Kent - Input Template (Excel)]] · **Toggles:** [[Bots/Clark Kent - AW-AZ Toggle Cheat Sheet]]

## A. Data this bot can collect (day-to-day)

### Systems touched

PrivateCompany1 CRM — CK-1 through CK-5 pipeline gated by Run_* toggles (columns AW–AZ).

### Input keys (52 columns A–AZ)

| Col | Field | Step |
|-----|-------|------|
| A | QuoteId | CK-1 |
| AS | ProgramName | CK-2 |
| AF | FinanceFirstPaymentDate | CK-5 |
| AW–AZ | Run_* toggles | CK-2, CK-4, CK-3, CK-5 |

Columns **B–AV** = policy export echo (EffectiveDate, CoverageName, VIN, billing, finance, customer, …). Full rubric: `E:\...\CLARK_KENT_COLUMN_RUBRIC.md`

### Runtime harvest

Per-step ran/skip/status, Card_Result enum, Schedule_Term months, composite Summary string.

Quote-only rows (no FinanceFirstPaymentDate): CK-1→2→4→3, **skip CK-5**.

### Related bots

- [[Projects/Remove Unprocessed Payments/10 Analysis|Remove Unprocessed]] — CK-4 only
- [[Projects/PrivateCompany1 Apply Pay Source_/10 Analysis|Apply Pay Source]] — payment method source
- [[Projects/PrivateCompany3 Policy Conversion/10 Analysis|PrivateCompany3 Conversion]] — parallel finance conversion path

---

## B. Output analysis (Excel / COMPLETE CSV)

### Excel input

`input_template.xlsx` — sheets **Input** + **Rules**; hub **Use template** regenerates file.

### Primary output

`{input}_COMPLETE_REMOVE_PROCESSED.csv`

### Summary columns (18)

QuoteId, Status, StepsRun, Program_Ran, Program_Name, Program_Status, Remove_Ran, Remove_Status, Card_Ran, Card_Result, Card_Status, Schedule_Ran, Schedule_Status, Schedule_Term, ErrorMessage, Summary, Worker, ProcessedAt

**Card_Result:** `CC set` | `Already CC` | `Monthly Invoice set` | `Already Monthly Invoice` | `No CC on file` | `Skipped` | `Error`

Plus up to **50 input echo columns** from export.

### Snapshot

`source/runs/<timestamp>/input_snapshot.csv`

### How to analyze

- Pivot `StepsRun` + step *_Status columns for pipeline funnel
- Filter `Card_Result = No CC on file` → payment sourcing queue
- Use B–AV echo for VIN/customer/billing reports **without re-scraping**
- Compare AW–AZ toggles to which steps actually ran (Program_Ran, Remove_Ran, …)

---

## C. Twilio (and email) outputs

**Title:** `Remove Processed Payments Bot Run Complete` (Clark Kent) — step success/failure counts.

**Email (QoL-N4):** Full QoL reference bot — COMPLETE attachment when enabled.

---

## D. Maximize collection (recommendations only)

| Field | Where seen | Suggested use |
|-------|------------|---------------|
| Full B–AV on every run | Input echo | Already in COMPLETE — primary analysis asset |
| Per-step timing | Worker logs | Ops metrics in run folder |
| Finance program options not chosen | CK-2 dialog | Optional notes in Summary |

---

## Links

- [[00 Overview]] · [[03 Input Output]] · [[09 Quality of Life]]
