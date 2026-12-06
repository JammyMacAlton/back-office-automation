---
tags:
  - project
  - bot
  - io
  - new-conversion-bot
---
# 03 Input Output — NEW CONVERSION BOT

## Auto CSV (key columns)

`Quote ID` (optional — echoed to Complete CSV for Excel mapping, not typed into PrivateCompany2), `Policy Number` (optional — typed into Producer Code Number after Customer Info on Auto rows; blank → notes `missing Policy Number`, run continues), `Customer First Name`, `Customer Last Name`, `Address`, `Customer Zip Code`, `City`, `State`, `VIN`, `Mileage`, `Unit Type`, `Protection`, `Term`, `Cost`, `Payment Day`, card fields (`Name On Card`, `Card Number`, `Expiration Month`, `Year`, `CVV`), `Email`, `Cell Phone`

**`Protection` column** — header must be `Protection` (or alias: `Protections`, `Protection Name`, `Plan Name`, `Warranty Plan`). Cell value = full PrivateCompany2 plan name (e.g. `PrivateCompany Autoplan 2 - EPT`). Not Quote ID or Policy Number. **Auto rows do not use `Coverage_DropDown`** — that column is Home-only (mixed sheets may include it; Auto ignores it).

Alias: `QuoteId` for Quote ID; `policy_number` for Policy Number.

## Home CSV (key columns)

`Quote ID` (optional pass-through). `Policy Number` column on template for consistency — **Home automation pending** (not typed yet). Property fields: `Year of Construction`, `Square Footage`, `Number of Bedrooms`, `Number of Bathrooms`, `Property Type`, `Protection`, **`Coverage_DropDown`**, `Term`, `Cost`, **`Effective Date`** (Coverage Start Date fallback if Today does not stick), **`Payment Day`** (first payment date on next page — unchanged), plus customer/contact/payment columns.

**`Coverage_DropDown` (Home rows only)** — second dropdown on Home Select Protections page (`select.coverage-names-select.combox`). When present, bot uses **`select_first_nonempty_option`** (skips blank placeholder row; CSV value ignored). Retries after Term if options load late (Homeplan 3/Homeplan 4). Legacy header `0` or `Coverage` still accepted on the sheet but not used for matching.

**Blank / 0 on Home property numbers:** `property_field_value` types **`0`** into PrivateCompany2 for Bedrooms, Bathrooms, Square Footage, and Year of Construction. The bot does not skip those inputs. Example: CSV `3,,0,1998` → PrivateCompany2 `3`, `0`, `0`, `1998`.

Home-only files only require those **headers** to exist; blank cells still run and type `0`. Mixed Home rows treat a **blank** in those columns as a validation error; a literal `0` still runs and types `0`.

## Mixed CSV

Include `Policy Type` = `Auto` or `Home` plus columns for both shapes (see `Samples/sample_combined_input.csv`). Mixed template may include **`Coverage_DropDown`** on the sheet — **Home rows use it** (`select_first_nonempty_option`; retry after Term); **Auto rows ignore it**.

## Output

| File | When |
|------|------|
| `{input}_Complete.csv` | Row finished (SUCCESS or FAIL recorded) |
| `{input}_Incomplete.csv` | Partial batch / coverage gaps (8.10 QoL) |

Result columns include: `quote_id`, `loan_id`, `name`, `policy_type`, `policy_number`, `status`, `error_type`, `error_message`, `timestamp`, `vin`, `email_used`, `notes`, `worker`

- **`quote_id`** — pass-through from input CSV `Quote ID` (PrivateCompany1)
- **`loan_id`** — Account # scraped from dealer loans list after finalize (matches name + term + policy type; amount soft-check)
- If no confident match: `loan_id` blank, note in `notes` (conversion can still be SUCCESS)

**`notes` payment fragments (8.10.20):** semicolon-joined with other notes — `card added`; `Provide Later — no card in CSV`; `card not added` (with reason when known); `card not attempted` (row failed before payment step)

**`error_type` / `error_message` (8.10.21):** pinpoint failures from visible PrivateCompany2 UI — e.g. `address_validation`, `duplicate_customer`, `email_invalid`, `credit_auth`, `protections_incomplete`, `coverage_dropdown`, `card_not_added`, `step1_unknown`. Message includes verbatim banner/field text when present.

## Samples

- `bots/NEW CONVERSION BOT/Samples/sample_auto_input.csv`
- `sample_home_input.csv`
- `sample_combined_input.csv`

## Code-backed details

## Template / samples

Hub **Use template** returns first available:
1. `Samples/sample_combined_input.csv`
2. `Samples/sample_auto_input.csv`
3. `Samples/sample_home_input.csv`
4. Fallback `input_template.csv` (header row with Quote ID + Policy Number + Auto columns)

## Hub behavior

- Does **not** auto-open COMPLETE CSV (`auto_open_complete=False`)
- Publishes `{input}_Complete.csv` or `{input}_Incomplete.csv` via `qol_helpers.publish_complete_results`
- Live **VIN Exists** counter increments on `error_type` vin already exists / vin error

## Config files

- `source/config.txt` — required `[CREDENTIALS]`
- `source/config.sample.txt` — copy template
- Optional `[BROWSER] chromium_path`
- Optional `[email]` — **standalone GUI only** (not wired in hub_run)
