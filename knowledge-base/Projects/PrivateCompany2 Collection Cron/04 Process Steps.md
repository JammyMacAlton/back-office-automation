---
tags:
  - project
  - bot
  - process
  - privatecompany2-collection-cron
---
# 04 Process Steps — PrivateCompany2 Collection Cron

**Source:** `payment_core.py`, `worker.py`  
**Portal:** PrivateCompany2 loan → **Payment History** gate → **Scheduled Payments** take-payment  
**Dealer slug:** `<dealer-store-2>`  
**Input:** CSV `Loan Id`, `Amount`

## End-to-end flow

```mermaid
flowchart TD
  row[Loan Id + Amount] --> esc{Amount > escalation_limit?}
  esc -->|yes| skipE[escalation_account]
  esc -->|no| gate[scan_payment_history_before_take_payment]
  gate -->|already_paid| skipP[already_paid]
  gate -->|already_attempted| skipA[already_attempted]
  gate -->|clear| sp[activate_scheduled_payments_for_take_payment]
  sp --> gate2[scan_scheduled_payments_attempts_before_charge]
  gate2 -->|attempt today| skipA2[already_attempted]
  gate2 -->|clear| charge[Fill amount → Take Payment]
  charge --> flash[Read flash → classify_payment_result]
  flash --> done[Write result row]
```

## Payment History gate (before any charge)

Navigate to `#payment-history` → parse transaction table + card attempt rows.

```mermaid
flowchart TD
  nav[Navigate Payment History] --> fast[Fast scan — page text + tr.pending]
  fast --> block{Blocking row today?}
  block -->|Approved Automated Payment| paid[already_paid]
  block -->|Profile Sale / failed / pending attempt| att[already_attempted]
  block -->|none| expand[Expand today detail rows — optional]
  expand --> deep[Deep DOM scan if still inconclusive]
  deep --> block
  block -->|still clear| ok[Proceed — cache attempt rows]
```

**Blocks collection today:**

| block_type | Detection |
|------------|-----------|
| `already_paid` | Payment History row dated **today** with status containing **approved** and type **automated payment** |
| `already_attempted` | Same-day **Profile Sale** / failed transaction / `tr.pending` / page-text fallback with today's MM/DD/YY timestamp |

Attempt rows cached per browser (`_LOAN_SCAN_CACHE`) for Scheduled Payments re-check without second crawl.

## Take-payment portal steps

| # | Step | Element |
|---|------|---------|
| 1 | Activate Scheduled Payments | Tab click from Payment History, or full `loan_url` reload on retry (3 attempts) |
| 2 | Second attempt gate | Reuse cached attempt rows — `scan_scheduled_payments_attempts_before_charge` |
| 3 | Enter amount | `#saved_payment_method_payment_form_amount` |
| 4 | Pre-submit | `#pre-submit` |
| 5 | Confirm modal | Wait `#modal-cancel-scheduled-payment` |
| 6 | Submit payment | `#admin_scheduled_payment_form_submit` |
| 7 | Read outcome | `#modal-flash-messages` → `classify_payment_result` |
| 8 | Cleanup | Close reveal modals; post-payment pause |

## Result classification (`classify_payment_result`)

| Status | Flash / pattern |
|--------|-----------------|
| `success` | "Thank You! Your Payment was Successful" / payment was successful |
| `insufficient_funds` | insufficient funds / unable to accept this payment |
| `declined` | declined by the card issuing bank |
| `expired_card` | expired / expiration |
| `invalid_card` | invalid card / card number |
| `error` | timed out / browser error / failed |
| `other` | Unrecognized message |

## Pre-charge skip statuses

| Status | Label |
|--------|-------|
| `escalation_account` | Escalation Account |
| `already_paid` | Already Paid |
| `already_attempted` | Already Attempted |

## Output columns

`worker_id`, `loan_id`, `amount`, `status`, `message`, `processed_at`

## Config

```ini
[rules]
escalation_limit = <cap limited price>
```

Default hardcoded escalation: **cap limited price**.

## Timing logs

Each loan logs Payment History scan duration and total seconds (including skips).
