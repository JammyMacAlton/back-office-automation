@echo off
rem PC2 Cron Chain - WEEKEND profile PRACTICE run (forced --dry-run): REAL sheet refreshes, bots only simulated (WOULD START).
rem Never starts a bot, never emails. Takes about 40 min (two refreshes).
setlocal
cd /d "%~dp0"
py -3 weekend.py --dry-run %*
set RC=%ERRORLEVEL%
echo.
echo Exit %RC%. Log is in the logs folder (weekend_*.log).
echo Press any key to close...
pause >nul
exit /b %RC%
