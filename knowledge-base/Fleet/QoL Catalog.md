---
tags:
  - fleet
  - catalog
  - qol
---
# Fleet QoL Catalog — canonical

> **This is the single source of truth for QoL IDs.** Adding a QoL feature means adding its ID
> here *in the same change*. Per-bot notes cite these IDs — they never define new ones.
>
> Per-bot adoption: [[Fleet/Coverage|Coverage matrix]] · Failsafes: [[Fleet/Failsafes Catalog]]

## Catalog

| ID      | Item                                                                                           | Typical implementation                                                    |
| ------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------- |
| QoL-01  | `{input}_COMPLETE_{TAG}.csv` filename marker; input columns echoed or not per bot              | All hub source bots                                                       |
| QoL-01b | `{input}_Incomplete_{TAG}.csv` when `attempted < total_jobs`                                   | PrivateCompany3, Upload, Conversion                                                 |
| QoL-01c | `{input}_Complete.csv` / `_Incomplete.csv` (capital C)                                         | PrivateCompany2 Upload                                                              |
| QoL-02  | Live ETA on run strip                                                                          | `eta_tracker.py` / standalone GUI                                         |
| QoL-03  | Default max step delay **1.5s** ceiling in drawer                                              | Fleet default                                                             |
| QoL-04  | Settle-aware delay — poll until page settled                                                   | Auth `dynamic_pause`, PrivateCompany3, Apply                                        |
| QoL-05  | Live counters (Total, Attempted, Remaining, …)                                                 | Adapter `_counters()`; manifest `counter_order` only orders them                                             |
| QoL-06  | Archive prior COMPLETE to `source/runs/prior_*`                                                | Framework + most adapters                                                 |
| QoL-N1  | Twilio run summary on finish                                                                   | `twilio_notify` or hub `command_center/twilio_notify`                     |
| QoL-N2  | Per-run SMS toggle `send_sms` in drawer                                                        | Hub job flag                                                              |
| QoL-N3  | RAM Efficiency — Manual vs dynamic workers                                                     | `ram_efficiency_workers` capability                                       |
| QoL-N4  | Email results — COMPLETE attachment                                                            | `email_notify.py` + `send_email` + `[email]`                              |
| QoL-N5  | **`results_ui`** live table + tabs + `results_hint`                                            | `bot_manifest.json` block                                                 |
| QoL-N6  | Auto-open COMPLETE on finish                                                                   | Most bots; Conversion hub: **off**                                        |
| QoL-N7  | Input snapshot per run                                                                         | FrameworkBotAdapter                                                       |
| QoL-N8  | **Bot run feedback loop** — success template + issue tracker                                   | Fleet: [[Projects/Command Center Hub/08 Bot Run Feedback Loop\|Hub 08]]   |
| QoL-N9  | Hub drawer **Review run** panel — status summary, Errors/Skips/Declines tabs, collapsible rows | Payment bots only: `privatecompany2-collection-cron`, `auth-cron`, `privatecompany2-loan-mod` |
| QoL-N10 | **`fix_action` column** on FAIL rows + `{input}_Fixes.xlsx` (sheet **Fixes**); auto-open Fixes when failures exist | NEW CONVERSION BOT `qol_helpers.publish_fixes_workbook` |

**QoL-05 clarification.** Counters come from the adapter's `_counters()`. The manifest's
`counter_order` is a *display ordering preference only* — the hub appends any counter missing
from that list (`command_center/ui/index.html`, `orderedCounterKeys`). Auditing the manifest
instead of the adapter reported three false gaps.

**QoL-N9 was in use before it was catalogued.** It is cited in Auth Cron, PrivateCompany2 Collection Cron
and PrivateCompany2 Loan Mod but had no definition until now — the exact drift this catalog exists to stop.

## Hub telemetry (not per-bot)

| Element | Behavior |
|---------|----------|
| `#cc-ram` (header) | RAM % · CPU % · Chrome MB · driver MB — ~1s poll |
| `#dr-ram` (drawer) | Visible when job running **or** Chrome/chromedriver processes exist |
| `resolve_latest_complete_output` | Open newest sibling COMPLETE if Excel locked primary file |

See [[Projects/Command Center Hub/02 UI Wireframe|Hub UI Wireframe]].

## Packaged EXE bots

Vendor `.exe` with no hub adapter: exempt from RAM/Twilio/email wiring (standalone UI only).

## Per-bot adoption block

Copy into `Projects/<Bot>/09 Quality of Life.md` and tick what the bot actually implements.

| ID | Built? | Notes |
|----|:------:|-------|
| QoL-01 | ☐ | suffix: `_COMPLETE_{TAG}.csv` |
| QoL-01b | ☐ | Incomplete on partial batch |
| QoL-02 | ☐ | |
| QoL-03 | ☐ | default step delay: {N}s |
| QoL-04 | ☐ | |
| QoL-05 | ☐ | counters: {list} |
| QoL-06 | ☐ | archive names: {list} |
| QoL-N1 | ☐ | SMS title: `{…}` |
| QoL-N2 | ☐ | |
| QoL-N3 | ☐ | adapter wired? yes/no |
| QoL-N4 | ☐ | `[email] enabled` |
| QoL-N5 | ☐ | tabs: {list or none} |
| QoL-N6 | ☐ | auto-open: yes/no |
| QoL-N7 | ☐ | |
| QoL-N8 | ☐ | link fleet [[Projects/Command Center Hub/08 Bot Run Feedback Loop\|08 Feedback Loop]] |
| QoL-N9 | ☐ | payment bots only |
| QoL-N10 | ☐ | `{input}_Fixes.xlsx` + fix_action column |

## Reference bots

| QoL depth | Bot |
|-----------|-----|
| Full | [[Projects/Remove Processed Payments Bot/09 Quality of Life\|Clark Kent]] — tabs, email, XLSX |
| Email + dollars | [[Projects/Apply to PrivateCompany1/09 Quality of Life\|Apply to PrivateCompany1]] |

## Known drift

`present-ui/src/data/fleetQol.ts` hardcodes 4 QoL items with no IDs, independent of this
catalog. Reconciling it to read from here is an open follow-up.
