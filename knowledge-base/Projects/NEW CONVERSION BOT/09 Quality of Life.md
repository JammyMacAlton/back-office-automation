---
tags:
  - project
  - bot
  - qol
  - new-conversion-bot
---
# 09 Quality of Life — NEW CONVERSION BOT

## Built

Live RAM/CPU telemetry; SMS on finish; hub_run.py entry (no Tk from CC)

## Shared fleet reference

| ID | Item |
|----|------|
| QoL-01 | `{input}_Complete.csv` / `_Incomplete.csv` naming |
| QoL-02 | Live ETA on run strip |
| QoL-03 | Default step delay 1.5s ceiling |
| QoL-04 | Settle-aware delay (where adopted) |
| QoL-N1 | Twilio run summary |
| QoL-N2 | Per-run SMS toggle (`send_sms`) |
| QoL-N3 | RAM Efficiency drawer mode |
| QoL-N5 | `results_ui` live table (Quote ID, Loan Id, Status, Message, Fix) |
| QoL-N6 | Auto-open Complete: **standalone yes**; hub **off** |
| QoL-N10 | `fix_action` on FAIL rows; `{input}_Fixes.xlsx` sheet **Fixes**; auto-open Fixes when failures exist |

## Code-backed details

## Built

- Thread RAM supervisor (not Process ram_efficiency)
- Live VIN Exists counter in hub
- `low_resource` Chrome preset (hub + standalone)
- Twilio SMS with aggregate stats (not per-row SMS body)
- Incomplete publish on stop/partial batch
- `publish_fixes_workbook` in `source/qol_helpers.py` — operator fix hints + Excel Fixes output

## Hub vs standalone

| Feature | Hub | Standalone GUI |
|---------|-----|----------------|
| Email results | No | `[email]` in config.txt |
| Auto-open COMPLETE | No | Yes (when complete, no failures) |
| Auto-open Fixes | Yes (when FAIL rows) | Yes (when FAIL rows) |
| RAM/CPU tiles | Log lines via on_ram_strip | Full GUI tiles |
