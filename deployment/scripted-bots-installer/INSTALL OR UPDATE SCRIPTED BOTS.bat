@echo off
title Install or update Scripted Bots (PC2 Cron Chain + daily reports)
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
    echo Python is not installed on this computer ^(the "py" launcher was not found^).
    echo Install Python 3.12 or newer from python.org first, then run this again.
    pause
    exit /b 1
)
py -3 "%~dp0install_scripted_bots.py" %*
echo.
pause
