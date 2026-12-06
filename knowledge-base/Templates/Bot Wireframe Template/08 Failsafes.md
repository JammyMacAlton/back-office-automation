---
tags:
  - template
  - bot
  - failsafes
---
# 08 Failsafes — {Bot Display Name}

> **Canonical IDs:** [[Fleet/Failsafes Catalog]] — cite `FS-P*` / `FS-B*` rather than
> inventing section names. Adoption: [[Fleet/Coverage]].

> **Template note:** Superset categories — delete what your bot does not implement.  
> **Example:** [[Projects/Remove Processed Payments Bot/08 Failsafes|Clark Kent guards]]

## Status taxonomy

Define clearly in this bot (hub counters depend on it):

| status | Meaning | Counted as |
|--------|---------|------------|
| `success` | Row completed intended action | {Completed / Removed / …} |
| `failure` | Expected skip (not found, session, business rule) | {Skipped / No Match / …} |
| `error` | Automation exception | Errors |
| `[OPTIONAL]` others | {processed, declined, duplicate, No Card, …} | {custom counters} |

## `[OPTIONAL]` Toggle / guard matrix

When steps are gated by Run_* columns or drawer flags:

| Toggle | Skip value | Run when |
|--------|------------|----------|
| `{Run_Foo}` | N | blank or Y + prerequisite column present |

Document per-step hard fails vs soft skips (Clark Kent: unknown program → `error`; confirm OK missing → still `done`).

## Session and navigation

| Condition | status | Action |
|-----------|--------|--------|
| Redirect to `login.aspx` | failure | {re-login retry once?} |
| Policy/loan not found | failure | log page error text |
| URL timeout | failure | do not proceed to portal steps |
| `[OPTIONAL]` Bad Address / Ineligible | failure | skip row, specific message |

## UI resilience (PrivateCompany1 CRM patterns)

- **Telerik menus:** `FindTelerikObject` / `$find` → DOM XPath fallback → menu button re-click
- **RadConfirm OK:** if not shown, log *may be nothing to remove* — choose hard fail vs soft success
- **Alerts:** `dismiss_alerts()` before/after confirm; AJAX settle wait
- **Native click only** where JS confirm causes deadlock (New Sale sell button)

## Retry and recovery

| Mechanism | Limit | When |
|-----------|-------|------|
| Re-login retry | 1× per quote | first failure mid-row |
| Worker cross-queue requeue | `retry_count < 1` | transient Error, not Bad Address |
| Renderer failsafe | hub module | refresh → browser restart |
| Rescue wave | 3–4 workers | all workers died, queue non-empty |
| `[OPTIONAL]` VIN exists | no retry | conversion bot — row failure, continue batch |

## Stop / partial batch

| Scenario | Behavior |
|----------|----------|
| User Stop | `stop()` then `force_stop()` if hung |
| Missing attempts | `[OPTIONAL]` publish `{input}_Incomplete_*.csv` |
| Excel lock on COMPLETE | write `{stem}_{timestamp}.csv` fallback |
| Archive | prior COMPLETE → `source/runs/prior_*` on next Start |

## `[OPTIONAL]` Domain-specific guards

Document bot-specific rules here (Clark Kent examples):

- CK-3: ACH never selected when AY=CC; Monthly Invoice dropdown missing
- CK-5: +1 month if AF same-month day passed; skip if no card on file
- Auth grid: skip duplicate same-day Processed; edit & authorize Not Processed row
- Apply Pay: same-card dedupe pre-queue; Bad Address not requeued

## Config fallback

- Missing local `Config.txt` → search sibling bot folders before validate error
- Twilio: skip SMS log line when `send_sms=false`

## Code-backed details

- {List `_check_*` functions and exact skip messages from source}
