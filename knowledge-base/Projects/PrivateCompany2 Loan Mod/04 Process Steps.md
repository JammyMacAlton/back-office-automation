---
tags:
  - project
  - bot
  - process
  - privatecompany2-loan-mod
---
# 04 Process Steps — PrivateCompany2 Loan Mod

**Source:** `payment_core.py`, `worker.py`  
**Portal:** PrivateCompany2 loan → Payment History + Loan Modification → Apply Discount **as Payment**  
**Dealer slug:** `<dealer-store-2>`  
**Input:** CSV `Loan Id`, `Amount`

## End-to-end flow

```mermaid
flowchart TD
  row[Loan Id + Amount] --> amt{Amount checks}
  amt -->|> escalation_limit| esc[escalation_account — skip]
  amt -->|> cap limited price| errCap[error — portal discount cap]
  amt -->|ok| ph[Navigate Payment History tab]
  ph --> scan{scan_payment_history}
  scan -->|empty| nfp[no_first_payment — skip]
  scan -->|blocked_today| aa1[already_applied — skip]
  scan -->|ok_to_apply| lm[Open Loan Modification tab]
  lm --> proc[find_processed_payment_today]
  proc -->|found| aa2[already_applied — skip]
  proc -->|none| modal[Apply Discount modal]
  modal --> pay[Select As a Payment + amount]
  pay --> save[Save → confirm OK]
  save --> verify[Reload loan mod → verify Processed row]
  verify -->|match| ok[success]
  verify -->|no| flash[Fall back to flash message classify]
```

## Pre-apply gates (in order)

| Gate | Function | Skip status | Trigger |
|------|----------|-------------|---------|
| Escalation | `is_escalation_amount` | `escalation_account` | Amount &gt; `escalation_limit` (default **cap limited price**, config `[rules]`) |
| Portal cap | hardcoded | `error` | Amount &gt; **cap limited price** |
| No payment history | `scan_payment_history` → `empty` | `no_first_payment` | Zero transaction rows |
| Same-day payment in history | `blocked_today` | `already_applied` | Approved/Pending payment dated **today** (local PC) |
| Processed discount today | `find_processed_payment_today` | `already_applied` | Loan Mod table: type Payment, label **Processed**, date today |

## Portal steps (when gates pass)

| # | Step | Detail |
|---|------|--------|
| 1 | Payment History | `navigate_to_loan_tab(..., "payment-history")` — up to 3 attempts |
| 2 | Loan Modification tab | Main tab or **more menu** hover (`#moretabs`); JS fallback if hidden |
| 3 | Apply Discount | Click `a[data-reveal-id="modal-apply-discount"]` |
| 4 | Discount type | Select **As a Payment** (radio `#loan_dealer_discount_discount_type_payment`) |
| 5 | Amount | `#loan_dealer_discount_discount_amount` — formatted `%.2f` |
| 6 | Submit | `#modal-apply-discount input[value="Save"]` |
| 7 | Confirm | `#modal-confirm-dialog a.yes` if shown |
| 8 | Verify | Reload loan mod tab; `verify_processed_discount_row` — Processed + amount + today |

## Loan Mod tab navigation failsafes

```mermaid
flowchart TD
  start[On loan page] --> vis{Loan Mod tab visible?}
  vis -->|yes| click[Click tab link]
  vis -->|no| more[Open more-tabs menu — ActionChains hover]
  more --> click2[Click hidden link or JS activate]
  click --> wait[#loan-modification + Apply Discount visible]
  click2 --> wait
  wait -->|timeout| reload[Full page reload + retry more menu]
  reload --> wait
```

## Output

| Column | Notes |
|--------|-------|
| status | success, already_applied, no_first_payment, escalation_account, error |
| message | Flash text or verify/skip detail |
| amount | From CSV |
| processed_at | ISO timestamp |

## Status labels (UI)

| Code | Label |
|------|-------|
| success | Payment Applied |
| already_applied | Already Applied |
| no_first_payment | No First Payment |
| escalation_account | Escalation |
| error | Error |

## Worker modes

Chunk list (`payment_worker`) or shared queue (`queue_payment_worker`) with poison-pill shutdown and optional `retire_event`.
