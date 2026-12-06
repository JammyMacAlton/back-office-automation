@echo off
rem Scheduled (Task Scheduler) launcher for the PC2 Sheet Refresh Bot.
rem Same as run_full.bat but with no "press any key" pause, so the task ends and the next time slot isn't skipped.
setlocal
cd /d "%~dp0"
py -3 run.py --mode full --scheduled
exit /b %ERRORLEVEL%
