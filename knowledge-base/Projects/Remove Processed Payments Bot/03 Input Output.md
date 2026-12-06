---
tags:
  - project
  - bot
  - io
  - remove-processed-payments-bot
---
# 03 Input Output — Remove Processed Payments Bot

## Driver columns (must understand)

| Col | Field | CK | Rule |
|-----|-------|-----|------|
| A | QuoteId | CK-1 | Required |
| AS | ProgramName | CK-2 | Value for program; blank → PrivateCompany |
| AF | FinanceFirstPaymentDate | CK-5 | First payment date for schedule |
| AW | Run_FinanceProgram | CK-2 | blank/Y=run, N=skip |
| AX | Run_RemoveUnprocessedPayments | CK-4 | blank/Y=run, N=skip |
| AY | Run_CCUpdate | CK-3 | blank/CC; Monthly Invoice; N=skip |
| AZ | Run_SchedulePayments | CK-5 | blank/0→60 mo; number=months; N=skip |

Columns B–AV are policy export echo fields (EffectiveDate, CoverageName, VIN, billing, etc.) — see full rubric in hub:

`bots/Remove Processed Payments Bot/CLARK_KENT_COLUMN_RUBRIC.md`

## Templates

- `input_template.csv`
- `input_template.xlsx` (sheet **Input**) — regenerated on **Use template** in Command Center

## Output

`{input}_COMPLETE_REMOVE_PROCESSED.csv` plus input snapshot under `source/runs/<timestamp>/`

## Quote-only rows

No `FinanceFirstPaymentDate` → run CK-1→2→4→3, **skip CK-5** schedule.

## Code-backed details

## Templates

- `input_template.csv`
- `input_template.xlsx` — **Input** sheet + **Rules** legend; regenerated on Use template; includes 9 example rows (QuoteIds <QUOTE_IDS>)

## Output (18 summary + up to 50 input echo)

Summary columns: QuoteId, Status, StepsRun, Program_Ran, Program_Name, Program_Status, Remove_Ran, Remove_Status, Card_Ran, Card_Result, Card_Status, Schedule_Ran, Schedule_Status, Schedule_Term, ErrorMessage, Summary, Worker, ProcessedAt

Card_Result: `CC set` | `Already CC` | `Monthly Invoice set` | `Already Monthly Invoice` | `No CC on file` | `Skipped` | `Error`

Snapshot: `source/runs/<timestamp>/input_snapshot.csv`

Full rubric: `bots/Remove Processed Payments Bot/CLARK_KENT_COLUMN_RUBRIC.md`
