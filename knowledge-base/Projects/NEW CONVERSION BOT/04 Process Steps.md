---
tags:
  - project
  - bot
  - process
  - new-conversion-bot
---
# 04 Process Steps — NEW CONVERSION BOT

**Source:** `privatecompany2_combined_conversion.py`, `conversion_runner.py`, `hub_run.py`  
**Portal:** PrivateCompany2 new quote (Auto or Home warranty) → protections → payment → finalize  
**Dealer:** `<dealer-store-2>`

## Mode detection

```mermaid
flowchart TD
  csv[Load CSV] --> hdr{Header analysis}
  hdr -->|Policy Type column| mixed[mixed — per-row Auto/Home]
  hdr -->|VIN + Mileage + Unit Type| auto[auto]
  hdr -->|Bedrooms / SqFt / Year of Construction| home[home]
  mixed --> rowMode[resolve_row_mode per row]
  auto --> quoteA[QUOTE_URL_AUTO]
  home --> quoteH[QUOTE_URL_HOME]
  rowMode --> quoteA
  rowMode --> quoteH
```

| Mode | Quote URL | Required specialty columns |
|------|-----------|----------------------------|
| **Auto** | `/quotes/new` | VIN, Mileage, Unit Type, State |
| **Home** | `/home_warranty/quotes/new` | Bedrooms, Bathrooms, SqFt, Year of Construction, Property Type, Coverage_DropDown, Deductible |
| **Mixed** | Per row | Policy Type + all Auto **and** Home columns on sheet |

Home apt column accepts `Apt/Suite/Unit` or legacy `Apt/Suit/Unit`.

## Shared row pipeline (`process_row`)

```mermaid
flowchart TD
  start[start_new_quote] --> fill{mode}
  fill -->|auto| fv[fill_customer_vehicle]
  fill -->|home| fp[fill_customer_and_property]
  fv --> s1a[advance_step1_auto]
  fp --> s1h[go_to_select_protections]
  s1a --> prot{Protections ready?}
  s1h --> prot
  prot -->|no| failT[FAIL — Protections timeout]
  prot -->|auto| pa[choose_protection_term_cost_auto]
  prot -->|home| ph[choose_protection_coverage_term_home]
  pa --> pd[set_payment_day_and_validate_term]
  ph --> pdate[select_payment_date_and_submit_home]
  pd --> contact[fill_contact_and_next]
  pdate --> contact
  contact --> phone{Home only}
  phone --> auth[_wait_and_handle_cell_phone_authorization]
  auth --> card[manual_payment_card_and_finalize]
  phone -->|auto skip| card
  card --> ty{Thank you h1?}
  ty --> loans[Loans list match Account #]
  loans --> ok[SUCCESS row]
```

Each row: up to **`max_retries + 1`** attempts (default 2 retries) on Chrome crash only.

---

## Auto — detailed steps

### 1. Start quote
- Navigate `QUOTE_URL_AUTO`
- Wait `#quote_customer_attributes_first_name`
- If already on protection info interstitial → click through

### 2. Fill customer + vehicle (`fill_customer_vehicle`)
- Clear SSN / DOB if visible (leave blank)
- First/last name, address, apt designator split (`APT_DESIGNATORS`), zip → city/state lookup
- VIN, mileage, unit type
- Credit authorization checkbox (`_ensure_credit_score_authorized`)

### 3. Step 1 → Protections (`advance_step1_auto`)
- Generic checkbox + Next (`_click_generic_checkbox_then_next` / `step1_next`)
- Poll up to **50s** for protections dropdown (`select.combox.label-select`)
- **VIN already exists** check after Next — see [[08 Failsafes]]
- Duplicate customer modal → Yes
- Address verification → Skip Address Validation + retry Next (when banner present)
- Vehicle details error check after address handling

### 4. Protections (`choose_protection_term_cost_auto`)
- Select **Protection** from CSV (fuzzy match against `PROTECTION_OPTIONS_AUTO`)
- **Term** — extract months from CSV; map to visible labels (36/48/60 Month/250,000)
- Confirm "Is this correct" → Yes
- Enter **Cost** from CSV (`_enter_cost_from_csv` — retries until value sticks)
- **Finance limit** — Provide Exception Reason if blocked (see failsafes)
- Click Protections Next; handle inline protection-options Next if shown
- **No `Coverage_DropDown` step** — Auto protections page has no `select.coverage-names-select` handling

### 5. Payment day (`set_payment_day_and_validate_term`)
- Set payment day from CSV on payment schedule step

### 6. Contact + email (`fill_contact_and_next`)
- Cell phone, email from CSV
- Invalid email → generate fallback `{cell}@example.net`
- Advance through customer info steps

### 6b. Producer Code Number (Auto only — `_enter_producer_code_number_auto`)
- After Customer Info Next, type CSV **Policy Number** into PrivateCompany2 **Producer Code Number** (`input[id$='_Producer_Code_Number']`)
- Example: `<POLICY_NO>`
- Blank Policy Number → skip typing, continue; output `notes` includes `missing Policy Number`

### 7. Card + finalize (`manual_payment_card_and_finalize`)
- Name on card, number, exp month/year, CVV (skip CVV if blank)
- Click `#finalize-button`
- Auto: `_maybe_skip_phone_verification`
- Output **`notes`**: `card added` | `Provide Later — no card in CSV` | `card not added` (+ reason) | `card not attempted` if payment never reached

### 8. Success detection
- Prefer `//h1[contains(.,'Thank you!')]` (40s wait on Home; Auto may finish without explicit h1)

### 9. Loan ID capture (`_capture_loan_id_from_loans_list`) — 8.10.6
- Navigate to `https://www.privatecompany2.example.com/dealers/<dealer-store-2>/loans` if list not visible
- Parse `tr.row.row-before-notes` rows: name, Account # (`div.acc_div span`), amount, term, HW badge (Home)
- Match CSV row: **name + term + policy type** (required); **amount** soft tolerance
- Exactly one match → `loan_id` = Account #; 0 or 2+ → blank + note in `notes`
- `quote_id` remains input CSV pass-through

---

## Home — detailed steps

### 1–2. Start + fill property (`fill_customer_and_property`)
- Customer address fields (apt alias supported)
- **Bedrooms, bathrooms, square footage, year of construction** via `property_field_value`:
  - CSV blank or numeric `0` (`0`, `0.0`, empty, `nan`) → type **`0`** into PrivateCompany2 (**not skipped**)
  - Real values (`3`, `1850`, `1998`) type as-is
  - Worked example: CSV `3` / blank / `0` / `1998` → PrivateCompany2 `3` / `0` / `0` / `1998`
- Property type dropdown always selects `home` (CSV `Property Type` is not used)
- Only skip: PrivateCompany2 input missing on the page → log `{col} issue` and continue

### 3. Step 1 → Protections (`go_to_select_protections` / `advance_from_step1_to_protections`)
- Same Next / address skip / duplicate modal loop as Auto (no VIN gate)
- 50s protections wait

### 4. Protections (`choose_protection_coverage_term_home`) — Home only
- Protection plan from `PROTECTION_OPTIONS_HOME`
- **`Coverage_DropDown` (Home rows only)** — when `select.coverage-names-select` is present, **`select_first_nonempty_option`** (skip blank placeholder; CSV ignored). Poll waits for non-empty text; **retry after Term** if first attempt not ready. Mixed-sheet Auto rows ignore this column.
- **Term** selection
- **Deductible** when plan triggers (`DEDUCTIBLE_TRIGGER_NAMES` — Homeplan 3/Homeplan 4/Electronics variants)
- **Coverage Start Date** — **Today first** (verify readback); CSV `Effective Date` only if Today does not stick. **Payment Day** / first payment date unchanged (next page after Protections Next).
- Cost entry + finance/term error checks
- Advance to payment steps

### 5. Payment date (`select_payment_date_and_submit_home`)
- Home-specific payment day / schedule submit

### 6–8. Contact, phone auth, card, thank-you
- `_wait_and_handle_cell_phone_authorization` (10s) on Home
- Same card finalize path as Auto

---

## Mixed CSV

- `Policy Type` = Auto | Home (aliases: vehicle, property, hw, etc.)
- Per-row blank check on mode-specific required columns (`validate_mixed_rows`)
  - Home mixed row: **empty** Bedrooms / Bathrooms / SqFt / Year → blocked before Chrome (`blank required`)
  - Home mixed row: literal **`0`** in those cells → run proceeds and types `0` (same as Home-only blank)
- Fallback: VIN without Year of Construction → Auto; reverse → Home
- Auto mixed rows leave the four Home property columns empty on purpose — Home fill never runs

---

## Hub vs standalone

| Entry | UI | Workers |
|-------|-----|---------|
| Command Center | `hub_run.py` — no Tk | Fleet / queue via adapter |
| Standalone EXE / GUI | `privatecompany2_combined_conversion.py` | RAM efficiency radio, CPU/RAM tiles, pause |

## Output row fields

`status` (SUCCESS / FAIL / SKIPPED), `error_type`, `error_message`, `email_used`, `notes`

## Timing / QoL

- Step pause ceiling: `BOT_PAUSE_SECONDS` env or **1.5s** default (`PAUSE_CEILING_DEFAULT`)
- Keystroke delay: **0.05s** between chars on sensitive fields
- Manual email grace: **30s** when portal requires operator email fix
