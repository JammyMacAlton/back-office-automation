---
tags:
  - project
  - bot
  - workers
  - auth-cron
---
# 05 Multi-Worker — Auth Cron

**Model:** Process, default 4; **no paste-only** (Amount required)

## Concurrent vs sequential

Shared queue

## Hub policy

- One **active job** hub-wide at a time
- Worker death → re-queue remaining rows (where adapter supports)
- RAM Efficiency: `command_center/ram_efficiency.py` scales toward slider max when RAM allows
