---
tags:
  - project
  - bot
  - architecture
  - privatecompany2-loan-mod
---
# 01 Architecture — PrivateCompany2 Loan Mod

```mermaid
flowchart LR
  CC[Command Center drawer] --> AD[adapter.py]
  AD --> SRC[source workers]
  SRC --> SYS[PrivateCompany2 (dealer <dealer-store-2>)]
  SRC --> OUT[COMPLETE CSV]
```

## Components

| Piece | Role |
|-------|------|
| `adapter.py` | validate / start / stop / status for hub |
| `bot_manifest.json` | id `privatecompany2-loan-mod`, inputs, outputs, capabilities |
| `source/` | Selenium scrape logic — **payment_core.py, worker.py** |

## Data flow

1. User picks CSV in Command Center drawer → `start_run(job)`
2. Adapter spawns workers (FrameworkBotAdapter Process, default 4)
3. Each row → portal automation → append result
4. Finish → COMPLETE CSV + optional Twilio SMS
