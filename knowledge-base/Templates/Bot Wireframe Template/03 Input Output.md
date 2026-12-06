---
tags:
  - template
  - bot
  - io
---
# 03 Input Output — {Bot Display Name}

> **Template note:** Document every input column, output column, and status value from source.  
> **Example:** [[Projects/Remove Processed Payments Bot/03 Input Output|Clark Kent 52-col I/O]]

## Input

### File format

| Accept | Template path |
|--------|---------------|
| `.csv` | `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\{Bot Folder}\input_template.csv` |
| `[OPTIONAL]` `.xlsx` | `{input_template.xlsx}` — sheet **Input** |

### Input columns

| Column | Aliases | Required | Notes |
|--------|---------|----------|-------|
| {Col A name} | {aliases} | Yes/No | {normalization, date formats} |
| … | … | … | … |

### Input parsing rules

- Encoding: `utf-8-sig`; delimiter sniff: `,`, `;`, tab, `|`
- Blank rows skipped
- `[OPTIONAL]` Non-digit QuoteIds {kept \| silently dropped}
- `[OPTIONAL]` Duplicate row dedupe at adapter start (first wins)

## `[OPTIONAL]` Drawer parameters (not in CSV)

| Key | Default | Options |
|-----|---------|---------|
| `{job_key}` | {default} | {enum list} |

Example: Auth Cron — `payment_type`, `method_source`

## Output

### Primary deliverable

| File | When |
|------|------|
| `{input_stem}_COMPLETE_{TAG}.csv` | Successful run (QoL-01) |
| `[OPTIONAL]` `{input_stem}_Complete.csv` / `_Incomplete.csv` | Upload / Conversion naming (capital C) |
| `[OPTIONAL]` `{input_stem}_Incomplete_{TAG}.csv` | Stop/crash with rows never attempted (QoL-01b) |

### Output columns

| Column | Description |
|--------|-------------|
| `worker_id` | Worker number |
| `{id column}` | Quote ID / Loan ID / Name |
| `status` | See status table below |
| `message` | Step summary or error text |
| `processed_at` | Timestamp |
| … | … |

`[OPTIONAL]` **Input echo:** up to N passthrough columns from input (Clark Kent: 50 echo + 18 summary)

### Status values

| status | Hub counter / label | Meaning |
|--------|---------------------|---------|
| `success` | {Counter name} | {…} |
| `failure` | {…} | {…} |
| `error` | Errors | {…} |
| … | … | … |

### `[OPTIONAL]` Dollar rollups

| Key | Meaning |
|-----|---------|
| `total_amount` | Sum of row amounts |
| `applied_amount` | Sum where status = success |

## Config files

| Section | Purpose |
|---------|---------|
| `[login]` | CRM / PrivateCompany2 username + password |
| `[twilio]` | `notify_phones`; secrets in `.env` |
| `[OPTIONAL]` `[email]` | SMTP — `enabled=true` for `send_email` |
| `[OPTIONAL]` `[PRIVATECOMPANY2]` | `dealer_slug`, store URLs |
| `[OPTIONAL]` `[CREDENTIALS]` | Conversion bot flat INI block |

## Run audit artifacts

| Artifact | Path |
|----------|------|
| Per-worker log | `source/runs/{stamp}/worker_{n}.log` |
| `[OPTIONAL]` Input snapshot | `source/runs/{stamp}/input_snapshot.csv` |
| Prior COMPLETE archive | `source/runs/{stamp}/prior_*` |

## Notifications

- **Twilio:** run summary on finish — toggle `send_sms`
- `[OPTIONAL]` **Email:** COMPLETE CSV attachment — toggle `send_email`

## Code-backed details

Fill from `read_*` / `write_*` in source after implementation:

- {Exact COMPLETE write fallback when file locked in Excel}
- {Sidecar outputs: output_cc.csv, download_log.csv, …}
