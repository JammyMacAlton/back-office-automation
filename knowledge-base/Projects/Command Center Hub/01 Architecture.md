---
tags:
  - project
  - command-center
  - architecture
---
# 01 Architecture — Command Center Hub

```mermaid
flowchart TD
  UI[index.html pywebview] --> API[app.py Api]
  API --> JM[job_manager]
  JM --> AD1[bot adapter]
  AD1 --> WK[Chrome workers]
  API --> MEM[memory_stats.py]
```

| Module | Role |
|--------|------|
| `command_center/ui/index.html` | Graph, drawer, live feed |
| `command_center/app.py` | Bridge: list_bots, start_run, get_memory_stats |
| `command_center/job_manager.py` | One job; event pump |
| `command_center/registry.py` | bots.json + bot_manifest.json |
| `bots/<Name>/adapter.py` | Plugin contract |

## E: install paths

| Path | Role |
|------|------|
| `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\` | Hub root |
| `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots.json` | Bot registry (16 enabled) |
| `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\bots\<Name>\` | Per-bot package |
| `C:\Users\<user>\OneDrive - PrivateCompany\Desktop\New UI for Bot Test\command_center\` | Hub Python + UI |

## user_prefs / output reveal

`user_prefs.resolve_latest_complete_output()` — when opening results, hub finds newest sibling `*_COMPLETE_*.csv` if Excel locked the primary path.

## Fleet hub job keys (all bots)

| Key | Purpose |
|-----|---------|
| `csv_path` | Input file path |
| `worker_count` | 1–12 (bot-specific default) |
| `worker_mode` | `manual` or `ram_efficiency` |
| `headless` | Chrome headless |
| `step_delay` | Selenium pause ceiling |
| `send_sms` | Twilio on finish (default true) |
| `send_email` | SMTP attachment on finish (where supported) |
| `output_dir` | Optional override |

**Hub rules:** One active job hub-wide; Stop calls `force_stop()` (terminate/kill Process workers; cooperative stop for thread bots).


