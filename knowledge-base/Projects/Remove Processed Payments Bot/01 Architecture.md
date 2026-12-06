---
tags:
  - project
  - bot
  - architecture
  - remove-processed-payments-bot
---
# 01 Architecture — Remove Processed Payments Bot

```mermaid
flowchart LR
  CC[Command Center drawer] --> AD[adapter.py]
  AD --> SRC[source workers]
  SRC --> SYS[PrivateCompany1 CRM]
  SRC --> OUT[COMPLETE CSV]
```

## Components

| Piece | Role |
|-------|------|
| `adapter.py` | validate / start / stop / status for hub |
| `bot_manifest.json` | id `remove-processed-payments-bot`, inputs, outputs, capabilities |
| `source/` | Selenium scrape logic — **payment_core.py, worker.py, gui.py, CLARK_KENT_COLUMN_RUBRIC.md** |

## Data flow

1. User picks CSV in Command Center drawer → `start_run(job)`
2. Adapter spawns workers (ClarkKentAdapter Process, default 4)
3. Each row → portal automation → append result
4. Finish → COMPLETE CSV + optional Twilio SMS

## Code-backed details

**`ClarkKentAdapter`** extends `FrameworkBotAdapter`.

| Module | Role |
|--------|------|
| `payment_core.py` | CK-1…CK-5 pipeline, XLSX template builder, 52-column rubric |
| `gui.py` / `local_run.py` | Standalone test UI (`RUN_GUI.bat`) |
| `CLARK_KENT_COLUMN_RUBRIC.md` | Column A–AZ definitions at **bot root** |

Input: CSV or `.xlsx` (sheet **Input**). Hub `ensure_input_template()` generates **`input_template.xlsx`** with 9 example QuoteIds.

Results UI: hub tabs All | Scheduled | Not scheduled | Errors.
