# Scheduling, keepalive and watchdogs

**Task Scheduler** runs everything unattended:

| Task | When | What |
|---|---|---|
| PC2 Cron Chain | weekdays early morning | `run_chain.bat` → `chain.py --unattended` |
| PC2 Cron Chain Weekend | Sat + Sun | `weekend.py` with its own switches and preflight |
| PC2 Cron Chain Watchdog | every 10 min from 5 AM | `weekend_watchdog.py` |
| PC2 Sheet Refresh Bot | 6:00, 11:00, 3:30 | `run_scheduled.bat` |
| Morning health check / overnight report | before and after the chain | `morning_health_check.py`, `overnight_report.py` |

**Bot Scheduler** (`scheduling/bot-scheduler/`) is a small PowerShell panel that lists the tasks it is told to watch,
describes their triggers in plain English, and lets the owner enable, disable or run them.

**Watchdog.** Covers what a run cannot report itself: a run that died (crash, reboot, power loss) or stalled. It writes
`WHAT_HAPPENED.txt`, emails and texts once per incident, and never starts, restarts or kills anything.

**Keepalive** (`scheduling/keepalive/`). A scheduled script that sends a "hello, world" to a dedicated agent in the Grok
Bot desktop app through UI Automation, verifies it was delivered, handles the app's update dialog, and saves and restores
any draft the user was typing. It keeps the agent app responsive for overnight work.
