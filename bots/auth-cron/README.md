# Auth Cron (Command Center)

PrivateCompany1 CRM **Add Payment** authorization — Credit Card or Paper Check.

Driven by Command Center (no desktop GUI). Pick CSV → set **Payment Type** + **Method Source** → Start.

## Input CSV

| Quote ID | Policy No | Amount |
|----------|-----------|--------|
| <QUOTE_ID> | <POLICY_NO> | <AMOUNT> |

Use **Use template** in the drawer for a starter file. Paste QuoteIds is **not** enabled (amount required).

## Config

Fill `[login]` in `Config.txt` / `source/Config.txt`.  
Twilio: `.env` + Standard roster in `[twilio] notify_phones`.

## Output / QoL (fleet)

| ID | Behavior |
|----|----------|
| QoL-01 | `{input}_COMPLETE_AUTH.csv` next to input; hub auto-opens on finish (not Stop) |
| QoL-02 | Live ETA in Command Center drawer |
| QoL-03 | Default max step delay **1.5s** |
| QoL-04 | Drawer value is **ceiling**; `dynamic_pause` polls CRM readiness and exits early (`BOT_PAUSE_SECONDS`, floor `BOT_PAUSE_FLOOR`) |
| QoL-05 | Remaining + Processed/Declined/Skipped/Duplicate/Errors counters |
| QoL-06 | Prior COMPLETE archived into `source/runs/` at Start |
| QoL-N1 | Twilio run summary on finish (`Auth Cron Run Complete`) |

## Payment grid pre-check (before Add / Edit)

Before opening Add Payment, Auth Cron reads the policy **Payments** grid (columns 5–10: Date, Type, Amount, Status, Method, Last4) and routes each quote:

| Route | Condition | COMPLETE CSV status | Example message |
|-------|-----------|---------------------|-----------------|
| Skip Processed | Same day, Processed, non-refund | `duplicate` | Already Processed — Finance Payment $XX.XX on 08/11/2026 (Processed). Skipped. |
| Skip Declined | Same day, Declined, non-refund | `skipped` | Payment already on file for today — … (Declined). Skipped. |
| Edit & Authorize | Same day, Not Processed, Credit Card, Last4 on file | `processed` / `declined` | Edited existing payment — Processed (Finance Payment $XX.XX on 08/11/2026) |
| Skip recent Processed | Processed **yesterday → 7 days back** (not today) | `skipped` | Payment made yesterday — … / Payment made on MM/DD/YYYY — … |
| Skip recent Refund | Refund in **7-day window including today** | `skipped` | Refund recently on file — … |
| Add Payment | No blocking row (e.g. Processed on 7/6 when today is 8/11) | per CRM | — |

**Edit path:** pencil icon on matching Not Processed row → `AddEditPaymentDialog` → fill amount/type/method → **Save & Authorize**. Paper Check always uses Add Payment.

Unit tests: `source/test_auth_duplicates.py` (grid routing + `parse_auth_reason` fixtures, no browser).

## Result columns (COMPLETE CSV)

| Column | Purpose |
|--------|---------|
| `status` | Hub counter bucket: `processed`, `declined`, `skipped`, `duplicate`, `auth_error`, `error` |
| `reason_code` | Stable filter key (uppercase snake) |
| `reason_detail` | One-line explanation |
| `message` | Full CRM/gateway text when available |

### reason_code reference

| reason_code | status | When |
|-------------|--------|------|
| `PROCESSED` | processed | Auth succeeded |
| `EDIT_PROCESSED` | processed | Edit Not Processed row → Processed |
| `EDIT_DECLINED` | declined | Edit path declined |
| `DECLINED_ISSUER` | declined | Gateway text (do not honor, NSF, etc.) |
| `DECLINED_GENERIC` | declined | Decline with no parseable sub-reason |
| `CARD_EXPIRED` | auth_error | Expired card on file |
| `CARD_INVALID` | auth_error | Invalid card number |
| `AUTH_GATEWAY_OTHER` | auth_error | Other gateway auth failure |
| `DUPLICATE_GATEWAY` | duplicate | Duplicate transaction at gateway |
| `ALREADY_PROCESSED_TODAY` | duplicate | Grid shows Processed today |
| `NO_CC_ON_FILE` | skipped | CC run but Paper Check (etc.) on file |
| `NO_PAPER_CHECK_ON_FILE` | skipped | Paper Check run but no check rail |
| `PAYMENT_ALREADY_TODAY` | skipped | Same-day payment on grid |
| `RECENT_PAYMENT` | skipped | Processed in 7-day window |
| `RECENT_REFUND` | skipped | Refund in 7-day window |
| `BROWSER_ERROR` | error | Selenium / submit failure |
| `TIMEOUT` | error | Result poll timed out |

### Run report (post-batch filter)

From the hub root:

```text
python command_center/auth_cron_run_report.py --input "path/to/file_COMPLETE_AUTH.csv"
python command_center/auth_cron_run_report.py --run 20260814_110704 --bot "Auth Cron"
```

Writes `{stem}_AUTH_SUMMARY.txt`, `{stem}_AUTH_by_reason/*.csv`, and `{stem}_AUTH_retry_cards.csv` (expired/invalid cards).
