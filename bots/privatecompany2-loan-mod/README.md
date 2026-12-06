# PrivateCompany2 Loan Mod

Applies **loan-modification discounts as payments** on PrivateCompany2 from a CSV of `Loan Id, Amount`.

## Command Center

Registered as `privatecompany2-loan-mod` under **PrivateCompany2 Tasks**.

**Interactive workflow map (detailed, click-through):** open [`docs/interactive_workflow_map.html`](docs/interactive_workflow_map.html) in a browser.

1. Pick Loan Id + Amount + Dealer CSV
2. Choose workers (1–12)
3. Run — results: `{input}_COMPLETE_LOANMOD.csv`

## Rules

- If the loan already has a **Payment** with status **Processed** dated **today** (this PC’s local date) → **Already Applied** (skipped; Reverted rows ignored)
- Amounts above portal cap (cap limited price) → **Over Cap Limited Price** (skipped, "Skipped - over the PrivateCompany2 cap limited price"; never submitted; checked first, toggle on or off)
- Amounts above `escalation_limit` in `Config.txt` → **Escalation** (skipped)
  - Command Center toggle **Allow payments over the escalation cap limited price (up to the PrivateCompany2 cap limited price)** (default OFF): when ON, amounts between the two cap limited prices is applied instead of skipped
- If the browser dies after **Save** but before the Processed row is checked → **Needs Review** ("Saved in PrivateCompany2 but not verified — check Payment History before rerun"). The bot never resubmits; it opens a fresh browser and re-checks once (read-only), upgrading to Payment Applied only if the Processed row is found
- **Ignore payments DECLINED today** (`ignore_same_day_declined`, v1.2.13, default OFF; set only by the PC2 Cron Chain's PrivateCompany2 Mail-In step): a Payment History row dated today whose status is Declined/Failed does not count as "payment already on file today". Approved, Pending, Processed or any other status today still skips the loan, and a Payment History with only declines still counts as **No First Payment**
- Dealer: `<dealer-store-2>`

## Config

- `Config.txt` / `source/Config.txt` — `[login]`, `[twilio] notify_phones`, `[rules] escalation_limit`
- `.env` / `source/.env` — Twilio SID / token / from-number

## Standalone exe

`PrivateCompany2 Loan Mod.exe` (+ `_internal`) is also copied here for double-click runs.
