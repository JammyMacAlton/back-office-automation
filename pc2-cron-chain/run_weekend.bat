@echo off
rem PC2 Cron Chain - WEEKEND profile (Sat+Sun): refresh -> PrivateCompany2 Collection Cron -> refresh -> Auth Cron Bot.
rem PRACTICE until config.json profiles.weekend.real_start AND both profiles.weekend.bots.<id>.real_start are true.
rem For Task Scheduler use:  run_weekend.bat --unattended   (no pause; exits with the run's exit code, 0 = PASS).
setlocal
cd /d "%~dp0"
py -3 weekend.py %*
exit /b %ERRORLEVEL%
