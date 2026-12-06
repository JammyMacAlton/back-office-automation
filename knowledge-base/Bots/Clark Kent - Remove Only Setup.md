# Clark Kent — Remove Only Setup

**Only** remove unprocessed payments (CK-4) — no finance program, card, or schedule.

Full template reference: [[Clark Kent - Input Template (Excel)]] (see **Extra recipe — Remove only**).

## Toggle columns

| Column | Letter | Value |
|--------|--------|--------|
| QuoteId | A | Your quote IDs |
| Run_FinanceProgram | AW | **N** |
| Run_RemoveUnprocessedPayments | AX | blank or **Y** |
| Run_CCUpdate | AY | **N** |
| Run_SchedulePayments | AZ | **N** |

Leave **AS** and **AF** blank.

## Pipeline

**CK-1** → **CK-4**

## Example

| QuoteId | AW | AX | AY | AZ |
|---------|----|----|----|-----|
| <QUOTE_ID> | N | *(blank)* | N | N |

## Output

- **StepsRun:** `CK-1,CK-4`
- **Remove_Status:** `done`

## Related

- [[Clark Kent - Input Template (Excel)]]
- [[Clark Kent - AW-AZ Toggle Cheat Sheet]]
