# PC2 Cron Chain

The unattended daily chain that does the collections work. Stdlib-only Python, started by Task Scheduler.

**Order.** Refresh (must pass) → PrivateCompany2 Collection Cron → refresh → Auth Inhouse → refresh → Auth Cron → PrivateCompany2 Mail-In →
dialer export → results email and SMS.

**How each step works.** The chain reads its sheet from the workbook through read-only Excel COM, exports a CSV, checks
the input (numeric IDs, duplicates, row range, reject share), writes rejected rows with a reason, then loads the bot's
`adapter.py` headless (`bot_job_runner.py`) and waits for the done event. It never clicks a bot's UI.

**Controls.** `panel.py` is a dark control panel with the step timeline, Practice/LIVE badge, Pause, Stop and a one-shot
lock override for the owner. `chain_status.json` drives it.

**Resilience.** Auto-resume retries only rows not yet attempted. A finished cron is never re-run; a started-but-unfinished
one is never restarted. `procwatch.py` warns if another hub bot is running at the same time. `WHAT_HAPPENED.txt` explains
any stop in plain English, with next steps for a person without an assistant.

**Reports.** `results_email.py` and `snapshot_email.py` build the email from the bots' own result files.
`overnight_report.py` sends a morning summary of everything that ran overnight, plus disk and restart warnings.

Code: [`pc2-cron-chain/`](../pc2-cron-chain/) (its own [README](../pc2-cron-chain/README.md) is the full runbook).
