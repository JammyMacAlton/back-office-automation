---
tags:
  - project
  - bot
  - workers
  - remove-processed-payments-bot
---
# 05 Multi-Worker — Remove Processed Payments Bot

**Model:** ClarkKentAdapter Process, default 4

## Concurrent vs sequential

Shared queue; results tabs: All / Scheduled / Not scheduled / Errors

## Hub policy

- One **active job** hub-wide at a time
- Worker death → re-queue remaining rows (where adapter supports)
- RAM Efficiency: `command_center/ram_efficiency.py` scales toward slider max when RAM allows
