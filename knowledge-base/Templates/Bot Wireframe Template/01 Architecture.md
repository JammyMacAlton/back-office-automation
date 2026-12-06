---
tags:
  - template
  - bot
  - architecture
---
# 01 Architecture — {Bot Display Name}

> **Template note:** Replace `{Bot}` placeholders. See [[Code Audit Summary]] for adapter patterns.  
> **Contract:** `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\docs\BOT_PLUGIN_CONTRACT.md`

```mermaid
flowchart LR
  CC[Command Center drawer] --> AD[adapter.py]
  AD --> WK[workers Process or Thread]
  WK --> PORTAL[PrivateCompany1 CRM or PrivateCompany2]
  WK --> OUT[COMPLETE CSV]
  AD --> NOTIFY[Twilio and or Email]
```

## Adapter pattern (pick one)

| Pattern | When to use | Examples |
|---------|-------------|----------|
| **`FrameworkBotAdapter`** | Standard queue + RAM + dedupe + notify chain | Apply to PrivateCompany1, Bring Inhouse, Loan Mod |
| **`ClarkKentAdapter`** | Extends Framework; XLSX + CK pipeline + tabs | Remove Processed Payments Bot |
| **Thread pool** | Selenium in threads, not Process | NEW CONVERSION BOT (`conversion_runner`) |

## Components

| Piece | Role |
|-------|------|
| `bot_manifest.json` | id, inputs, outputs, capabilities, **`results_ui`** |
| `adapter.py` | Hub contract: `validate` / `start` / `stop` / `status` / `force_stop` |
| `source/{core}.py` | Portal automation (`payment_core`, `crm_bot`, `auth_core`, …) |
| `source/worker.py` | Queue consumer; optional `retire_event` for RAM mode |
| `source/twilio_notify.py` | Run-complete SMS |
| `[OPTIONAL]` `source/email_notify.py` | SMTP attachment on finish |
| `[OPTIONAL]` `source/gui.py` | Standalone UI — **hub never loads** |
| `[OPTIONAL]` `{RUBRIC}.md` | Column / operator reference at bot root |

## Data flow

1. User configures drawer → hub builds **job dict** → `adapter.validate(job)`
2. On Start: archive prior outputs → spawn workers (Manual or RAM Efficiency)
3. Each row/item → core function → `result` event → live counters + optional COMPLETE append
4. Finish: write/publish COMPLETE → Twilio → `[OPTIONAL]` email → auto-open output

## Hub job keys (minimum)

| Key | Purpose |
|-----|---------|
| `csv_path` | Absolute path to input file |
| `worker_count` | 1–12 |
| `worker_mode` | `manual` \| `ram_efficiency` |
| `headless` | Chrome headless |
| `step_delay` | Selenium pause ceiling (often default 1.5s or 0) |
| `send_sms` | Twilio on finish (default true) |
| `[OPTIONAL]` `send_email` | Email attachment on finish |
| `[OPTIONAL]` `{bot-specific}` | e.g. `payment_type`, `method_source`, `low_resource` |

## Event queue (adapter → hub)

Push onto `event_queue` (do not block caller thread):

- `progress` — log lines, live counter updates
- `result` — one row finished (feeds results table)
- `step_done` — `[OPTIONAL]` mid-row step label (PrivateCompany3 live Steps column)
- `done` — finish summary + output paths
- `error` — fatal job error

## `[OPTIONAL]` Advanced wiring

- **Isolated imports** (`load_bot_chain`) — avoid shadowing hub `memory_stats`
- **Renderer failsafe** — `run_with_renderer_failsafe` refresh → browser restart
- **Input snapshot** — copy CSV to `source/runs/{stamp}/input_snapshot.csv`
- **Rescue wave** — `queue_supervision.try_spawn_rescue_wave` when workers die with queue left
