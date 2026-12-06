---
tags:
  - project
  - bot
  - architecture
  - new-conversion-bot
---
# 01 Architecture — NEW CONVERSION BOT

```mermaid
flowchart LR
  CC[Command Center drawer] --> AD[adapter.py]
  AD --> SRC[source workers]
  SRC --> SYS[PrivateCompany2]
  SRC --> OUT[COMPLETE CSV]
```

## Components

| Piece | Role |
|-------|------|
| `adapter.py` | validate / start / stop / status for hub |
| `bot_manifest.json` | id `new-conversion-bot`, inputs, outputs, capabilities |
| `source/` | Selenium scrape logic — **privatecompany2_combined_conversion.py, conversion_runner.py, hub_run.py, memory_stats.py** |

## Data flow

1. User picks CSV in Command Center drawer → `start_run(job)`
2. Adapter spawns workers (Thread workers via thread_ram_supervisor (default 2, max 12); Manual or RAM Efficiency)
3. Each row → portal automation → append result
4. Finish → COMPLETE CSV + optional Twilio SMS

## Code-backed details

### Isolated import chain (`adapter.py` → `load_bot_chain`)

Hub loads bot modules in isolation so `memory_stats` from Command Center is not shadowed by bot-local `source/memory_stats.py`. Entry path for hub runs: **`hub_run.py`** (no Tkinter).

### Thread workers (not Process)

| Mode | Implementation |
|------|----------------|
| Manual | Fixed thread pool via `conversion_runner.py` |
| RAM Efficiency | `thread_ram_supervisor.py` — 0.25s poll loop, ramp every 10s |

`force_stop()` is **cooperative only** (no process kill — threads).

### Hub job flags

`csv_path`, `worker_count`, `worker_mode`, `headless`, `step_delay`, `send_sms`, **`low_resource`** (lighter Chrome flags).

### Telemetry

`memory_stats.py` feeds RAM/CPU to hub log strip (`on_ram_strip`); standalone GUI shows full tiles.
