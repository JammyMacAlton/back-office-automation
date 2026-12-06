---
tags:
  - project
  - bot
  - workers
  - privatecompany2-collection-cron
---
# 05 Multi-Worker — PrivateCompany2 Collection Cron

**Model:** FrameworkBotAdapter Process, default 4

## Concurrent vs sequential

Shared queue

## Hub policy

- One **active job** hub-wide at a time
- Worker death → re-queue remaining rows (where adapter supports)
- RAM Efficiency: `command_center/ram_efficiency.py` scales toward slider max when RAM allows
