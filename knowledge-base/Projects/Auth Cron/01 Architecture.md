---
tags:
  - project
  - bot
  - architecture
  - auth-cron
---
# 01 Architecture — Auth Cron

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
| `bot_manifest.json` | id `auth-cron`, inputs, outputs, capabilities |
| `source/` | Selenium scrape logic — **auth_core.py, worker.py, auth_bot.py** |

## Data flow

1. User picks CSV in Command Center drawer → `start_run(job)`
2. Adapter spawns workers (Process, default 4; **no paste-only** (Amount required))
3. Each row → portal automation → append result
4. Finish → COMPLETE CSV + optional Twilio SMS

## Code-backed details

**Custom `BotAdapter`** (~600 lines) — not `FrameworkBotAdapter`.

| Module | Role |
|--------|------|
| `auth_core.py` | Grid scan cols 5–10, `authorize_payment`, Add Payment dialog |
| `worker.py` | Process worker + optional renderer failsafe |
| `app.py` | Standalone desktop UI — hub never launches |
| `email_notify.py` | SMTP COMPLETE attachment on finish |

Drawer params passed as job keys: `payment_type`, `method_source` (not in CSV).

Chain: `auth_core` → `twilio_notify` → `email_notify`.
