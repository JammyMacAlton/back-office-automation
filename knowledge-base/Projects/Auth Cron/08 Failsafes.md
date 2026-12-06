---
tags:
  - project
  - bot
  - failsafes
  - auth-cron
---
# 08 Failsafes — Auth Cron

## Grid skip rules (no browser dialog)

These routes prevent duplicate charges before Add/Edit opens:

### Same-day guards (non-refund rows only)

| Route | COMPLETE `status` | Example message |
|-------|-------------------|-----------------|
| Processed today | `duplicate` | Already Processed — Finance Payment $XX.XX on 08/11/2026 (Processed). Skipped. |
| Declined today | `skipped` | Payment already on file for today — … (Declined). Skipped. |

### Edit instead of add (Credit Card only)

Same-day **Not Processed** row with Credit Card method + Last4 matching an on-file card → edit pencil path. Avoids second payment row when CRM left a pending auth.

### 7-day lookback window (`RECENT_PAYMENT_DAYS = 7`)

| Route | Window | COMPLETE `status` |
|-------|--------|-------------------|
| Recent Processed | Yesterday back through 7 days (excludes today) | `skipped` |
| Recent Refund | 7 days including today | `skipped` |

**Important:** Processed payment from 7/6 when today is 8/11 → **Add Payment allowed** (outside window).

Refund types excluded from same-day Processed/Declined scan but caught by refund window.

## Method Source unavailable

If drawer Method Source not in `ddlMethodSource` options:

- Row skipped — `status=skipped`
- Message: `Skipped: no Credit Card (on file: …)` or Paper Check variant
- `available_methods` column lists real dropdown values (filters placeholders: Select, --, etc.)

## Duplicate transaction detection

Alert / dialog phrases (`DUPLICATE_DIALOG_PHRASES`):

- duplicate transaction / duplicate payment
- already been processed
- transaction has already / payment has already

→ `status=duplicate` without re-submitting.

## Authorization error vs decline

| Outcome | `status` | Triggers |
|---------|--------|----------|
| Card expired / invalid | `auth_error` | "credit card has expired", "invalid card", etc. |
| Processor decline | `declined` | decline, not approved, do not honor |
| Success | `processed` | processed, approved, authorized, or grid still "Not Processed" after submit |

## Payments tab resilience

`open_payments_tab_legacy`: 2 attempts → refresh → Telerik tab fallback. Failure → `Error: Could not open Payments tab`.

## Fill/submit retries

`_fill_and_submit_payment_dialog`: up to **3 attempts** with postback pause between.

Amount re-verified before `btnProcess` click; re-types if field value drifted.

## Result poll timeouts

10 iterations × postback pause. Unresolved → `Error: timed out waiting for result`.

Iframe error path retries **btnSave** click up to 3 times before giving up.

## Browser session policy

`BrowserSessionLost` raised when Chrome dies — worker **does not auto-open a new browser** for that row mid-flight.

- Transient WebDriver errors on live session → row `error`, browser stays open for next quote
- Dead session → worker logs and stops/restarts per hub policy

## Stop / pause (QoL-04)

- `StopRequested` if Command Center stop event set during `dynamic_pause` or poll loop
- Drawer step delay is **ceiling** (`BOT_PAUSE_SECONDS`); bot exits early when CRM page settled
- Postback ceiling default 8s (`BOT_POSTBACK_SETTLE_SECONDS`)

## Fleet overlays

Auth Cron worker does **not** use `run_with_renderer_failsafe` in current source — relies on per-step Selenium waits + tab refresh fallback.

Command Center still provides: force stop, ETA counters (QoL-05), prior COMPLETE archive (QoL-06), Twilio summary (QoL-N1).

## CSV / config validation

- Quote ID required per row; Excel-style IDs normalized (`<QUOTE_ID>.0` → `<QUOTE_ID>`)
- Amount required; currency symbols stripped
- Missing `[login]` username/password → startup error

## What Auth Cron does **not** do

- No UpdateFinanceProgram / RemoveUnProcessed / ScheduleFinPmts (see Bring Inhouse or Clark Kent)
- No policy cancellation
- No per-row re-login retry inside `authorize_payment()` — session errors become row errors unless worker restarts browser
