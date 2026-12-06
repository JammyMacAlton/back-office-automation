---
tags:
  - project
  - bot
  - process
  - remove-processed-payments-bot
---
# 04 Process Steps — Remove Processed Payments Bot (Clark Kent)

Runs the **Clark Kent CK pipeline** per policy export row. Hub label: **Clark Kent**. Source: `payment_core.py` → `process_quote_row()`.

Supports CSV or Excel **Input** sheet (52 columns A–AV export + 4 Run_* toggles AW–AZ).

## Pipeline order

```mermaid
flowchart TD
  q[CK-1 Open policy QuoteId A] --> ck2{Run_FinanceProgram AW}
  ck2 -->|Y/blank + ProgramName col| p2[CK-2 UpdateFinanceProgram]
  ck2 -->|N| ck4
  p2 --> ck4{Run_RemoveUnprocessed AX}
  ck4 -->|Y/blank| p4[CK-4 Payments menu Remove UnProcessed]
  ck4 -->|N| ck3
  p4 --> ck3{Run_CCUpdate AY}
  ck3 -->|CC or Monthly Invoice| p3[CK-3 ddlFinancePaymentMethod_change]
  ck3 -->|N| ck5
  p3 --> ck5{Run_SchedulePayments AZ + AF date}
  ck5 -->|Y/blank + card ready| p5[CK-5 Schedule All Finance Payments]
  ck5 -->|N or no AF or no card| done[Write 18-col summary + input echo]
  p5 --> done
```

**Fixed step order:** CK-1 → CK-2 → CK-4 → CK-3 → CK-5 (each gated by its Run_* toggle).

## Driver columns (Excel letters)

| Col | Field | CK | Toggle / value |
|-----|-------|-----|----------------|
| **A** | QuoteId | CK-1 | Required |
| **AS** | ProgramName | CK-2 | Program **value** when CK-2 runs; blank → **PrivateCompany** |
| **AW** | Run_FinanceProgram | CK-2 | Blank/Y run; **N** skip |
| **AX** | Run_RemoveUnprocessedPayments | CK-4 | Blank/Y run; **N** skip |
| **AY** | Run_CCUpdate | CK-3 | Blank/**CC** = card on file; **Monthly Invoice**; **N** skip |
| **AF** | FinanceFirstPaymentDate | CK-5 | First schedule date |
| **AZ** | Run_SchedulePayments | CK-5 | Blank/**0** → **60 mo**; number → that many months; **N** skip |

**Term (X)** is export passthrough only — scheduling uses **AZ**, not Term.

Legacy aliases still map: `RunRem`, `RunCard`, `Term=Y/N`.

## CK-1 — Open policy

- Navigate `policy.aspx?policyid={QuoteId}`
- Fail fast if redirected to `login.aspx` or page error (not found / denied)
- Wait policy shell + resolve live `policyid`

## CK-2 — Update finance program

When `Run_FinanceProgram` blank/Y **and** file has ProgramName column:

1. Resolve `financeId`:
   - Numeric ProgramName → use as ID
   - Known map: `PrivateCompany` → `1`, `PrivateCompany3 Funding` → `9`
   - Else open **Financing** tab → Telerik combo lookup by visible text
2. `fetch()` POST `/secure/sales/policy.aspx/UpdateFinanceProgram` with `{ id, financeId }`
3. AJAX settle

Skipped when AW=N or no ProgramName column in file.

## CK-4 — Remove UnProcessed Payments

When `Run_RemoveUnprocessedPayments` blank/Y:

1. Open **Payments** tab
2. Hover `#ibtnMenu` on payments grid → Telerik context menu
3. Click menu item `RemoveUnProcessedPmts` (text match remove unprocessed payments)
4. Click RadWindow **OK** if confirm appears
5. AJAX settle

(Same CRM action as Bring Inhouse `GetAjaxManager().ajaxRequest("RemoveUnProcessed")` but via **Payments menu UI path**.)

## CK-3 — Payment method

When `Run_CCUpdate` not N:

| AY value | Target | `card_ready` for CK-5 |
|----------|--------|------------------------|
| blank / CC | Card on file in dropdown | **true** if CC active |
| Monthly Invoice | Select Monthly Invoice option | **false** (schedule skipped) |
| N | Step skipped | false |

Mechanism on **Details** tab:

```
ddl.value = <option>;
ddlFinancePaymentMethod_change(ddl, "contactid=NNN", "<policyid>");
```

**Never selects ACH.** CC-only for schedule eligibility.

`Card_Result` values: `CC set` | `Already CC` | `Monthly Invoice set` | `Already Monthly Invoice` | `No CC on file` | `Skipped` | `Error`

## CK-5 — Schedule All Finance Payments

Runs when AZ schedules **and** AF date present **and** CK-3 left a card ready.

### Date rules (`FinanceFirstPaymentDate`)

| Case | Adjustment |
|------|------------|
| Date ≥ today | Use as-is |
| Same month, day already passed | **+1 calendar month** (`rolled`) |
| Past month (stale export) | **Skip schedule** (`stale`) — row still success for other steps |

### Schedule execution (primary — menu path)

1. Payments tab → menu → **Schedule All Finance Payments**
2. RadPrompt: enter month count (from AZ: blank/0→**60**)
3. Fill `#FinFirstPaymentDate` when visible
4. Prompt OK → `FinTermPromptValidate` → Confirm Adding Payments (**radconfirm**) OK
5. **8s minimum settle** after confirm (`CK5_SCHEDULE_SETTLE_SECONDS`) — intentional wall-clock wait

### Fallback — postback

If menu path never gets confirm acceptance:

```
__doPostBack("ctl00$ContentPlaceHolder1$RadAjaxManager1",
  "ScheduleFinPmts=<count>|<YYYY-MM-DD>");
```

Same pattern as PrivateCompany1 Bring Inhouse but month count comes from **AZ** not fixed 60 days.

## Quote-only rows

QuoteId + toggles but **no FinanceFirstPaymentDate** → CK-1 → CK-2 → CK-4 → CK-3; **no CK-5**.

## Output

`{input}_COMPLETE_REMOVE_PROCESSED.csv` — 18 summary columns + ~50 input columns echoed.

Key summary fields: `StepsRun`, `Program_Ran`, `Remove_Ran`, `Card_Ran`, `Card_Result`, `Schedule_Ran`, `Schedule_Term`, `Summary`.

Input snapshot archived to `source/runs/<timestamp>/input_snapshot.csv`.

Full column rubric: bot `CLARK_KENT_COLUMN_RUBRIC.md` + Excel Rules sheet.
