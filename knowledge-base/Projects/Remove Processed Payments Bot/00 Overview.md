---
tags:
  - project
  - bot
  - overview
  - remove-processed-payments-bot
  - clark-kent
---
# 00 Overview — Remove Processed Payments Bot (Clark Kent)

> Command Center id: `remove-processed-payments-bot` · Category: **PrivateCompany1 Conversion Tasks**  
> Code: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\Remove Processed Payments Bot\`

## Summary

**Clark Kent** — processes 52-column PrivateCompany1 policy exports with **Run_*** toggles (columns AW–AZ) to run CK-1 through CK-5 pipeline steps per row.

| Field | Value |
|-------|-------|
| Hub card name | **Clark Kent Bot v1.1.0** |
| Version | 1.1.0 |
| Systems | PrivateCompany1 CRM |
| Workers | Process via `ClarkKentAdapter`, default 4; Manual + RAM Efficiency |
| Input | CSV or Excel **Input** sheet — 52 columns A–AZ (see rubric) |
| Output | `{input}_COMPLETE_REMOVE_PROCESSED.csv` (18 summary + 50 input echo columns) |
| Config | `Config.txt` [login] |

## CK pipeline (gated by toggles)

| Step | Action | Toggle column |
|------|--------|---------------|
| CK-1 | Open policy | (always) QuoteId col A |
| CK-2 | Update finance program | AW `Run_FinanceProgram` |
| CK-4 | Remove unprocessed payments | AX `Run_RemoveUnprocessedPayments` |
| CK-3 | Card on file / Monthly Invoice | AY `Run_CCUpdate` |
| CK-5 | Schedule finance payments | AZ `Run_SchedulePayments` |

Full column map: [[03 Input Output]] and hub `CLARK_KENT_COLUMN_RUBRIC.md`.

## Navigation

- [[Bot Wireframes Index]]
- [[01 Architecture]] · [[04 Process Steps]] · [[08 Failsafes]] · [[09 Quality of Life|QoL]] · [[10 Analysis|Analysis]]

## Code-backed details

| Hub card name | **Clark Kent** (id: `remove-processed-payments-bot`) |
| Manifest capabilities | `privatecompany1_crm_login`, `update_finance_program`, `remove_unprocessed_payments`, `card_on_file`, `schedule_finance_payments`, `csv_quoteid_input`, `ram_efficiency_workers` |
| Adapter | `ClarkKentAdapter` extends `FrameworkBotAdapter` |
| Input | CSV **or Excel** (sheet **Input**), 52 cols A–AZ |
| Standalone | `RUN_GUI.bat` → `source/gui.py` |

## Canonical install (E:)

> **Source of truth:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\Remove Processed Payments Bot\`  
> Hub root: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\` · Registry: `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json`

## E: manifest vs adapter

| Source | Capabilities |
|--------|--------------|
| **`bot_manifest.json` (E:)** | `privatecompany1_crm_login`, `remove_processed_payments`, `csv_quoteid_input`, `ram_efficiency_workers` |
| **`adapter.py` (ClarkKentAdapter)** | Above plus `update_finance_program`, `remove_unprocessed_payments`, `card_on_file`, `schedule_finance_payments` |

Manifest description: **50-column** policy export + RunRem/RunCard toggles. Rubric/doc: **52 columns A–AZ** (includes Run_* toggles AW–AZ). Use rubric as operator truth.

**results_hint:** Live Quote ID outcomes — use Scheduled to confirm CK-5 payments were applied.
