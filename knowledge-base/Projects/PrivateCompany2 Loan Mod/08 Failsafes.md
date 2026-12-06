---
tags:
  - project
  - bot
  - failsafes
  - privatecompany2-loan-mod
---
# 08 Failsafes — PrivateCompany2 Loan Mod

**Source:** `payment_core.py`, `worker.py`

## Skip rules (never opens Apply Discount)

| Status | Condition | Typical message |
|--------|-----------|-----------------|
| `escalation_account` | `amount > escalation_limit` (default cap limited price) | Exceeds limit — escalation account |
| `no_first_payment` | Payment History table empty | No first payment has been made |
| `already_applied` | Same-day row in Payment History (Approved/Pending) | Payment already on file today — skipped Mail In apply |
| `already_applied` | Processed Payment in Loan Mod discounts table today | Payment already applied today (Processed $X on date) |

## Hard errors (no skip)

| Condition | Status |
|-----------|--------|
| Invalid amount (non-numeric) | `error` |
| Amount > cap limited price | `error` — exceeds PrivateCompany2 discount limit |
| Timeout waiting for tabs/modal | `error` |
| WebDriverException | `error` — Browser error |

## Duplicate-apply protection

```mermaid
flowchart LR
  PH[Payment History scan] -->|today payment| SKIP1[already_applied]
  PH -->|historical only| LM[Loan Mod table scan]
  LM -->|Processed Payment today| SKIP2[already_applied]
  LM -->|none| APPLY[Apply Discount]
  APPLY --> RELOAD[Reload + verify Processed row]
  RELOAD -->|match amount + today| OK[success]
  RELOAD -->|no row| FLASH[Use flash or verify error text]
```

**Date matching:** Uses local PC calendar day with zero-padded and unpadded day variants (`August 06` / `August 6`).

**Processed detection:** Green `span.label.round.success` containing "processed"; ignores **Reverted** alert rows.

## Post-submit verification

Success requires **reload proof** — a Processed row matching amount and today's date. Flash message alone is fallback when verify fails.

`classify_modification_result`: success if "discount was applied successfully"; error tokens in flash → `error`.

## Navigation retries

- `navigate_to_loan_tab`: **3** attempts per tab (payment-history / loan-modification)
- Loan Mod panel timeout → full `driver.get(loan_url)` + more-menu retry
- `_activate_loan_modification_via_js` last resort

## Worker / browser policy

| Behavior | Detail |
|----------|--------|
| Per-loan exception | Caught in `_process_one` → `error` row; worker continues |
| Worker fatal | `worker_error`; Chrome quit in `finally` |
| Stop mid-run | `worker_stopped` with processed count |
| Queue mode | Poison `None`; unreliable `Queue.empty()` — poll until poison |

## Config

```ini
[rules]
escalation_limit = <cap limited price>
```

## Operator notes

- **Mail-in / manual payment same day** — blocked by Payment History gate even if Loan Mod table empty
- **Amount mismatch on verify** — may report error even if flash looked successful
- **More-tabs menu** — Foundation hover; bot uses ActionChains + JS fallback for headless reliability
- **No browser auto-restart** — unlike Upload bot; session errors surface as row/worker errors

## Fleet overlays

- Command Center stop → `worker_stopped`
- RAM Efficiency retire → exit after current loan
- Step delay via hub `selenium_pause` when available (interruptible)
