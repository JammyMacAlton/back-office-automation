---
tags:
  - project
  - bot
  - process
  - auth-cron
---
# 04 Process Steps — Auth Cron

Authorizes finance payments on PrivateCompany1 CRM policies. Source: `auth_core.py` → `authorize_payment()`.

Drawer settings (Command Center): **Payment Type** (default `Finance Payment`) + **Method Source** (`Credit Card` | `Paper Check`).

## Input (one row)

| Column | Aliases | Required |
|--------|---------|----------|
| Quote ID | Policy ID, `quoteid` | Yes |
| Policy No | Contract Number | No (logged only) |
| Amount | Payment Amount, Auth Amount | Yes — normalized to 2 decimals |

Output: `{input_stem}_COMPLETE_AUTH.csv` with `status`, `message`, `payment_type`, `method_source`, `available_methods`.

## High-level flow

```mermaid
flowchart TD
  load[Load CSV row] --> login[Login masterframe.aspx]
  login --> policy[Open policy + Payments tab]
  policy --> grid[Read Payments grid cols 5-10]
  grid --> route{scan_payment_action}
  route -->|skip_*| skip[Write skipped/duplicate row]
  route -->|edit_authorize| edit[Click Edit Payment pencil]
  route -->|add_payment| add[Click Add Payment]
  edit --> iframe[AddEditPaymentDialog iframe]
  add --> iframe
  iframe --> fill[ddlPaymentType + ddlMethodSource + amount]
  fill --> auth[btnProcess Save and PrivateCompany8]
  auth --> poll[Poll grid 10x for new status]
  poll --> write[Classify + write result]
```

## Step 1 — Login + open policy

- Login URL: `masterframe.aspx` (not homepage-only path)
- Policy URL: `policy.aspx?policyid={quote_id}`
- Wait `#ctl00_ContentPlaceHolder1_DetailsFormView_hdnPolicyId`
- **QoL-04:** `dynamic_pause` polls document ready + jQuery idle + ASP.NET AJAX before continuing

## Step 2 — Payments tab

Legacy XPath tab click (`//ul//li//a/span/span[contains(.,'Payments')]`).

On failure: refresh page → fallback `open_policy_tab("Payments")` via Telerik tab strip.

Wait for payment grid rows: `//div[@class='rgDataDiv' and contains(@id,'DetailsFormView_rgPayment')]//tbody//tr`

## Step 3 — Payments grid read (columns 5–10)

| Col index | Field | Used for |
|-----------|-------|----------|
| 5 | Date | Same-day / 7-day window checks |
| 6 | Type | Refund vs payment routing |
| 7 | Amount | Duplicate amount compare |
| 8 | Status | Processed / Declined / Not Processed |
| 9 | Payment Method | Credit Card vs other |
| 10 | AccountNumLast4 | Edit-path eligibility |

`fetch_table_rows()` scrolls grid top/bottom to load all rows; captures `Edit Payment` link when present.

## Step 4 — Grid routing (`scan_payment_action`)

Evaluated **in order** for today's date (`MM/DD/YYYY`) and **Method Source = Credit Card** unless noted:

| Route | Condition | Action |
|-------|-----------|--------|
| `skip_processed` | Same day, **Processed**, non-refund type | No dialog — COMPLETE status `duplicate` |
| `skip_declined` | Same day, **Declined**, non-refund | No dialog — status `skipped` |
| `edit_authorize` | Same day, **Not Processed**, Credit Card method, Last4 in on-file CC set | Click pencil → dialog → authorize |
| `skip_recent_processed` | **Processed** dated yesterday → 7 days back (not today) | Skip |
| `skip_recent_refund` | Refund type in 7-day window including today | Skip |
| `add_payment` | No blocking row | Click **Add Payment** link |

**Edit eligibility** (`_edit_row_eligible`): Method Source drawer must be **Credit Card**; row must be Not Processed + Credit Card method + Last4 matches a Last4 already seen on other CC rows in grid.

**Paper Check** always uses **Add Payment** path (no edit shortcut).

## Step 5 — Add/Edit Payment dialog

Iframe: `AddEditPaymentDialog`

| Control | Name / ID | Value |
|---------|-----------|-------|
| Payment Type | `ddlPaymentType` | Drawer value (default Finance Payment) |
| Method Source | `ddlMethodSource` | Credit Card or Paper Check |
| Amount | `#rntPaymentAmount` | CSV amount (typed char-by-char with random 80–200ms delay) |

Submit: `#btnProcess` (**Save & Authorize** for CC; **Add Payment** for check).

Up to **3 fill/submit attempts** on transient errors.

If Method Source missing → `MethodSourceUnavailable` → skip row with on-file methods listed.

## Step 6 — Result polling (`_poll_authorization_result`)

Up to **10 polls**:

1. Re-read grid; `compare_and_print(old_data, new_data)` for new/changed row
2. New row or increased row count → read Status column
3. Map `Not Processed` → **`Processed`** (authorization succeeded pending CRM label)
4. On stall: check browser alerts for duplicate phrases
5. If still in iframe: read `#lblErrorMessage`; handle Declined, duplicate, or re-enter amount if "$0" error

Final status classified by `classify_authorization_message()` → `processed` | `declined` | `duplicate` | `skipped` | `auth_error` | `error`.

## Edit path message format

When grid route was `edit_authorize` and CRM returns Processed/Declined:

```
Edited existing payment — Processed (Finance Payment $XX.XX on 08/13/2026)
```

## Unit tests

Grid routing only (no browser): `source/test_auth_duplicates.py`
