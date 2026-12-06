---
tags:
  - project
  - bot
  - qol
  - auth-cron
---
# 09 Quality of Life — Auth Cron

## Built

QoL-N1 run summary SMS; Twilio toggle; RAM Efficiency; **QoL-N8** auto [[Run Log]] + `error_rules.json`; **QoL-N9** hub **Run review** drawer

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
| QoL-N8 | Auto Obsidian [[Run Log]] after each run; shared payment error rules + bot overrides |
| QoL-N9 | Hub drawer **Review run** panel — summary, Errors/Skips/Declines tabs, collapse rail, resizable width (Command Center **v0.3.3+**) |

## Code-backed details

| QoL-04 | Drawer step delay is **ceiling**; `dynamic_pause` polls CRM/AJAX readiness (`BOT_PAUSE_SECONDS`, floor `BOT_PAUSE_FLOOR`) |
| QoL-N4 | Email results with CSV attachment |
