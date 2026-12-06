---
tags:
  - project
  - bot
  - failsafes
  - new-conversion-bot
---
# 08 Failsafes — NEW CONVERSION BOT

**Source:** `privatecompany2_combined_conversion.py`

## Outcome matrix

| status | Meaning | Counts as hard fail? |
|--------|---------|----------------------|
| SUCCESS | Thank-you or completed finalize | No |
| FAIL | Portal/bot error mid-row | Yes |
| SKIPPED | Credit inquiry outdated (abort) | No — intentional skip |

---

## VIN already exists (Auto only)

**When:** After Step 1 Next, before protections load (`advance_step1_auto` poll loop).

```mermaid
flowchart TD
  next[Step 1 Next] --> chk[_check_vin_already_exists_error]
  chk --> modal{modal-vin-warning OPEN?}
  modal -->|yes| fail[FAIL — error_type VIN already exists]
  chk --> alert{#vin-alert visible + already exists?}
  alert -->|yes| fail
  chk --> field{VIN field_errors visible?}
  field -->|already exists| fail
  field -->|no| ok[Continue to protections]
```

**Detection (tight — avoids false positives):**
- `#modal-vin-warning` must be **open** (Foundation `.open`, not hidden in DOM)
- `#vin-alert` must be displayed with "already exists" text
- Field errors **scoped to VIN input container** only

**On fail:** Dismiss modal if possible; row **FAIL**; protections/payment skipped; **next CSV row continues**.

**Operator fix:** Replace VIN in CSV with unused VIN; re-run row.

---

## Address validation

**When:** Banner / field errors: "more information is needed", apartment/suite required, address invalid class.

```mermaid
flowchart TD
  issue[_address_verification_issue_present] --> skipCB[Click Skip Address Validation checkbox]
  skipCB --> retry[Retry Next — check-customer-existence / submit-start-application]
  retry --> prot[Wait for protections]
```

- Checkbox target: Foundation custom span inside `label[for='quote_customer_attributes_skip_address_validation']`
- JS force-check fallback if span click fails
- **Does not fail row** — handled inline during Step 1 advance

---

## Vehicle details error (Auto)

**When:** PrivateCompany2 shows "problem with vehicle details" (bad VIN decode).

- `_check_vehicle_details_error` → **RuntimeError** with page text → row **FAIL**

---

## Protections timeout (8.10.21 — exact Step 1 diagnosis)

**When:** `select.combox.label-select` not visible within **50s** after Step 1.

- `_classify_step1_blocker()` reads visible PrivateCompany2 signals (not a guess)
- `error_type`: `address_validation` | `duplicate_customer` | `credit_auth` | `step1_field_error` | `step1_unknown`
- `error_message`: verbatim banner/field text when present
- Home also runs proactive address skip after Next (Auto parity)
- Row **FAIL** — no generic *Protections dropdown did not appear*

---

## Protections incomplete (Home — payment page)

**When:** `#quote_first_payment_date` never appears after Protections.

- `error_type`: `protections_incomplete`
- `error_message`: `last OK: {step}` + visible blocker (e.g. *Cost must be set*)
- Tracks sub-steps: Protection → Coverage → Term → Coverage Start Date → Yes → Cost → Protections Next

---

## Credit inquiry outdated

**When:** Exception message contains `"credit inquiry"` OR operator abort flag.

- Returns **SKIPPED** (`error_type: credit_inquiry_outdated`)
- Not counted as hard failure in stats

---

## Finance limit / cost exception (Auto)

**When:** Cost triggers `.finance-limit.invalid` on protections page.

1. Click **Provide Exception Reason**
2. Type: `privatecompany correct price has been inputted`
3. Submit exception
4. If cost still won't stick after retries → **RuntimeError** from `_enter_cost_from_csv`

---

## Protection / term / effective date (Home)

| Check | Fail behavior |
|-------|---------------|
| `_check_protection_effective_term_error` | RuntimeError — effective term mismatch |
| Deductible select missing for Homeplan 3/Homeplan 4/Electronics | Logged; may block proceed |
| Expire year not in dropdown | Log + field error |

---

## Duplicate customer modal

**When:** `#modal-found-customer-email` visible after Step 1 Next.

- Clicks **Yes** (`#yes-button-modal` or global Yes button)
- **Risk:** Creates second application for same email — row may still **SUCCESS**
- Operator should verify PrivateCompany2 for unintended duplicates

---

## Email validation

- `_check_email_error` — invalid email classes / `ul.invalid` list
- After retries exhausted → **FAIL** `error_type=email_invalid` with verbatim `ul.invalid` text
- Fallback email from cell: Auto `@example.net`, Home `@example.com`
- `_force_set_email` with JS verify loops
- Manual grace **30s** when GUI allows operator fix (`MANUAL_EMAIL_GRACE_SECONDS`)

---

## Cell phone authorization (Home)

- `_handle_cell_phone_authorization_modal` — authorize or skip when modal appears after contact step
- Timeout 10s wait on Home path

---

## Chrome crash / session recovery

```mermaid
flowchart TD
  err[Exception] --> chrome{Chrome-ish error?}
  chrome -->|yes + retries left| restart[restart_browser_and_login]
  restart --> retry[Retry full process_row]
  chrome -->|no| fail[FAIL with error_type]
  chrome -->|max retries| fail
```

**Chrome-ish keywords:** invalid session id, chrome not reachable, disconnected devtools, session deleted, browser restart needed

**Retries:** `max_retries` default **2** (3 total attempts)

**Between rows:** `_check_chrome_alive` before protection selection — raises restart-needed if dead

---

## Abort / pause (GUI)

| Control | Effect |
|---------|--------|
| Pause | `wait_if_paused` blocks between steps |
| Abort current row | `abort_current` → credit-inquiry-style skip or fail path |
| Stop fleet | Workers drain / hub stop |

---

## Phone verification skip (Auto)

- `_maybe_skip_phone_verification` after finalize — dismisses optional phone verify interstitial when present

---

## Header / row validation (pre-run)

- `validate_headers` — missing columns abort before browser
- `validate_mixed_rows` — per-row blank specialty fields → listed in preflight issues
- `detect_mode` ValueError if headers ambiguous

---

## Known operator pitfalls

| Pitfall | Mitigation |
|---------|------------|
| False VIN exists fail | Ensure modal truly open; hidden DOM copy ignored by design |
| Duplicate customer Yes | Review email collisions in PrivateCompany2 |
| Cost rounding | CSV normalized to 2 decimal places before type; Cost never reads Correct; `0.00` is not a stuck Cost |
| Blank CVV | Typed as given (including `0`) |
| Home Coverage Start Date | **Today** first; CSV Effective Date if Today does not stick |
| Low RAM | GUI recommends worker count via `memory_stats` / RAM efficiency mode |

## Fleet overlays (Command Center)

- Hub entry skips Tk — same `process_row` logic via `conversion_runner`
- Thread RAM supervisor / worker stagger in low-resource builds
- Stop → chromedriver cleanup + incomplete result publish (adapter-dependent)
