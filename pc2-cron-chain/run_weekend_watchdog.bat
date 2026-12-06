@echo off
rem PC2 Cron Chain - WATCHDOG (task 'PC2 Cron Chain Watchdog', daily from 5:00 AM local every 10 min for 14 h, since 2026-10-22). Watches the MAIN chain (chain.py):
rem reports a dead/stalled LIVE run (WHAT_HAPPENED.txt + one email/SMS to Owner). Quiet while the chain is off or practising.
rem Never starts a bot, never re-runs a cron, never restarts or kills anything.
rem Add --dry-run to just look.
setlocal
cd /d "%~dp0"
py -3 weekend_watchdog.py %*
exit /b %ERRORLEVEL%
