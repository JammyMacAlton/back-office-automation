---
tags:
  - project
  - bot
  - workers
  - new-conversion-bot
---
# 05 Multi-Worker — NEW CONVERSION BOT

**Unlike most fleet bots, this uses threads + thread supervisor — not Chrome Process workers.**

| Mode | Behavior |
|------|----------|
| Manual | Fixed N thread workers drain shared queue |
| RAM Efficiency | `thread_ram_supervisor.py` spawns/retires threads from live RAM (0.25s loop, ramp every 10s) |

Default worker count: **2** (heavier per-row work than QuoteId-only scrapes).

## Telemetry

Standalone GUI polls `memory_stats.py` every **1s**: RAM %, CPU %, Chrome MB, active worker count.

Command Center header chip shows fleet RAM/CPU via `command_center/memory_stats.py` (adapter loads bot chain in isolation — see README note on import shadowing).

## Hub policy

One active job hub-wide. Stop → force chromedriver cleanup + post-Stop RAM hold (~12s) on drawer strip.
