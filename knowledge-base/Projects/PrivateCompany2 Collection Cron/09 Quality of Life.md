---
tags:
  - project
  - bot
  - qol
  - privatecompany2-collection-cron
---
# 09 Quality of Life — PrivateCompany2 Collection Cron

## Built

Twilio; RAM Efficiency; **QoL-N8** auto [[Run Log]] + `error_rules.json`; **QoL-N9** hub **Run review** drawer (tabs, collapse rail, resizable width); FrameworkBotAdapter snapshot, dedupe, email + Twilio; finish line reports captured **count and dollar total**

## Shared fleet reference

| ID | Item |
|----|------|
| QoL-01 | `<built-in function input>_COMPLETE_*.csv` naming |
| QoL-02 | Live ETA on run strip |
| QoL-03 | Default step delay 1.5s ceiling |
| QoL-04 | Settle-aware delay (where adopted) |
| QoL-N1 | Twilio run summary |
| QoL-N2 | Per-run SMS toggle (`send_sms`) |
| QoL-N3 | RAM Efficiency drawer mode |
| QoL-N8 | Auto Obsidian [[Run Log]] after each run (`sync_run_feedback` via `mirror_run`); shared `bots/_shared/payment_error_rules.json` + bot `error_rules.json` |
| QoL-N9 | Hub drawer **Review run** panel — status summary, Errors/Skips/Declines tabs (capped rows), collapse rail; drag left edge to resize drawer (default 720px, saved in browser) |

## Code-backed details

| QoL-N8 | Appends status counts, top skip/error reasons, and charge-after-history-scan anomalies (e.g. loan <LOAN_ID>) to [[Run Log]] |
| QoL-N9 | Payment bots only (`privatecompany2-collection-cron`, `auth-cron`, `privatecompany2-loan-mod`); other bots keep **View errors** list. Command Center **v0.3.3+** |
