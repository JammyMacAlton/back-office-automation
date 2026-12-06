# PrivateCompany2 Collection Cron

Command Center bot that submits **collection payments** on PrivateCompany2 loans from a Loan ID + Amount CSV.

## Run from hub

1. Select **PrivateCompany2 Collection Cron**.
2. Choose your payments CSV.
3. Click **Start** — workers run inside Command Center (no separate `.exe` window).
4. Output: `{input_stem}_COMPLETE_COLLECTION.csv`

## Config

- `Config.txt` — PrivateCompany2 `[login]`, `escalation_limit`, Twilio phones
- `.env` — Twilio credentials
