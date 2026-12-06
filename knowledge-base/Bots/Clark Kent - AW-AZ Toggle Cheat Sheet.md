# Clark Kent — AW–AZ Toggle Cheat Sheet

Quick reference — full **Input template** with all 9 example rows: [[Clark Kent - Input Template (Excel)]].

## Toggle columns

| Column | Letter | CK | Blank | Value | Skip (N) |
|--------|--------|-----|-------|-------|----------|
| Run_FinanceProgram | AW | CK-2 | Run | Y | N |
| Run_RemoveUnprocessedPayments | AX | CK-4 | Run | Y | N |
| Run_CCUpdate | AY | CK-3 | CC (default) | CC / Monthly Invoice | N |
| Run_SchedulePayments | AZ | CK-5 | 60 mo | 48, 60, etc. | N |

## Other drivers

| Column | Letter | Role |
|--------|--------|------|
| QuoteId | A | Required |
| ProgramName | AS | CK-2 program value (blank → PrivateCompany) |
| FinanceFirstPaymentDate | AF | CK-5 first pay date |

## Template example rows (Input sheet)

| Row | QuoteId | Recipe | AW | AX | AY | AZ |
|-----|---------|--------|----|----|----|-----|
| 2 | <QUOTE_ID> | Full run (60 mo) | blank | blank | blank | blank |
| 3 | <QUOTE_ID> | Quote only | blank | blank | blank | blank |
| 4 | <QUOTE_ID> | Skip remove | blank | **N** | blank | **N** |
| 5 | <QUOTE_ID> | Skip finance | **N** | blank | blank | **N** |
| 6 | <QUOTE_ID> | CC + schedule 60 | blank | blank | **CC** | **60** |
| 7 | <QUOTE_ID> | Monthly Invoice | blank | blank | **Monthly Invoice** | **N** |
| 8 | <QUOTE_ID> | Skip payment | blank | blank | **N** | **60** |
| 9 | <QUOTE_ID> | Schedule 48 mo | blank | blank | blank | **48** |
| 10 | <QUOTE_ID> | Payment only | **N** | **N** | **Monthly Invoice** | **N** |

## Notes

- **Monthly Invoice** switches away from card if card is on file.
- **CC** never selects ACH — ACH-only → *no CC on file*.
- After **Monthly Invoice**, CK-5 skips (no card ready).
- Template sample QuoteIds — replace or delete before run.

## Related

- [[Clark Kent - Input Template (Excel)]]
- [[Clark Kent - Remove Only Setup]]
- [[Clark Kent - Inhouse Schedule Run 2026-08-12]]
