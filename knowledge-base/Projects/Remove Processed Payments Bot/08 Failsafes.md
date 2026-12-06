---
tags:
  - project
  - bot
  - failsafes
  - remove-processed-payments-bot
---
# 08 Failsafes — Remove Processed Payments Bot (Clark Kent)

## Per-column Run_* toggles (AW–AZ)

Each CK step is independently gated — failures in one step do not auto-skip later steps unless the exception aborts the whole row.

| Toggle | N / Skip | Blank / Y |
|--------|----------|-----------|
| **Run_FinanceProgram (AW)** | CK-2 skipped | Run if ProgramName column exists |
| **Run_RemoveUnprocessedPayments (AX)** | CK-4 skipped | Remove via Payments menu |
| **Run_CCUpdate (AY)** | CK-3 skipped | CC or Monthly Invoice per value |
| **Run_SchedulePayments (AZ)** | CK-5 skipped | Schedule if AF date + card ready |

**Legacy headers** still honored: `RunRem` → remove, `RunCard` → CC update, `Term=Y/N` → schedule when AZ absent.

## CK-2 guards

- AW=N → log `SKIPPED — Run_FinanceProgram=N`; no program change
- No ProgramName column in file → CK-2 skipped even if AW=Y
- Unknown program name → `RuntimeError` with combo options list → row `error`
- Program resolves to empty financeId → row `error`

## CK-4 guards

- Confirm OK not shown → logged as *may be nothing to remove* — still `done` (not a hard fail)
- Menu click uses hover + Telerik `FindTelerikObject('rcmPaymentsMenu').show()`

## CK-3 guards

| Situation | Outcome | CK-5 |
|-----------|---------|------|
| Only ACH on file, AY=CC | `No CC on file — ACH only` | Skipped |
| Monthly Invoice target missing | `Monthly Invoice not in payment dropdown` | Skipped |
| Dropdown missing | Error message, `card_ready=false` | Skipped |
| AY=N | Skipped | Skipped unless card already active from prior state |
| Monthly Invoice set | Success CK-3, `card_ready=false` | Skipped by design |

ACH is **never** selected for CC mode.

## CK-5 guards

Schedule **skipped** (row may still be `success`) when:

| Condition | `ck5_outcome` |
|-----------|---------------|
| AZ=N or legacy Term=N | skipped |
| No FinanceFirstPaymentDate (AF) | skipped — quote-only row |
| `card_ready=false` after CK-3 | skipped - no CC |
| Stale AF date (past month, not same-month roll) | skipped - stale date |
| Monthly Invoice was CK-3 target | skipped — no card |

### +1 month rule (same month)

If AF day already passed **in current calendar month** → date rolled forward one month before schedule (logged in Summary).

### Menu vs postback (anti double-schedule)

Primary menu path must reach **Confirm Adding Payments** acceptance.

Postback `ScheduleFinPmts=count|date` runs **only** when menu confirm never succeeded — prevents scheduling twice on partial menu success.

If **both** menu and postback fail → row `error` with combined exception text.

### Confirm dialog retry

If confirm dialog still open after first OK → **one retry click** only; still open → `RuntimeError`.

### Settle timing

After confirm OK: fixed **8s** wall-clock settle (`CK5_SCHEDULE_SETTLE_SECONDS`) — does not use early-exit QoL postback pause (CRM applies rows slowly).

## CK-1 / session guards

- Redirect to login → `failure` — Session expired
- Policy URL never matches QuoteId → `failure`
- Page error text containing not found / invalid / denied → `failure`

## Pipeline exception handling

Uncaught exception mid-pipeline → row `error`, `steps_run` lists CK steps completed before failure, structured log `[CK … | Quote …]`.

## Fleet overlays (Command Center)

`run_with_renderer_failsafe` in `worker.py`:

| Trigger | Action |
|---------|--------|
| Renderer timeout | Refresh tab → retry row |
| Refresh insufficient | Quit → new Chrome → login → retry (logged as renderer failsafe restart) |
| Stop | force_stop + chromedriver cleanup |

## Output / audit failsafes

- QoL-06: prior COMPLETE archived to `source/runs/` at Start
- 18 summary columns + full input echo for filter/audit without re-opening CRM
- `StepsRun` uses internal CK ids; human columns use prefixes Program/Remove/Card/Schedule

## Example AW–AZ recipes (template rows)

| Recipe | Pipeline |
|--------|----------|
| Blank toggles + AF | CK-1→2→4→3→5 (60 mo) |
| Quote only (no AF) | CK-1→2→4→3 |
| AX=N | CK-1→2→3 (no remove) |
| AW=N | CK-1→4→3 |
| AY=Monthly Invoice, AZ=N | CK-1→2→4→3 invoice; no schedule |
| AY=N, AZ=60 | CK-1→2→4→5 (no card step) — schedule fails no CC unless card already on policy |

Replace template QuoteIds (<QUOTE_IDS>) before production runs.

## Related bots

| Need | Use |
|------|-----|
| Fixed 60-**day** postback + PRIV123 + History note | **PrivateCompany1 Bring Inhouse** |
| Payments grid auth routing | **Auth Cron** |
| Policy cancel form | **PrivateCompany1 Cancellation Cron** |
