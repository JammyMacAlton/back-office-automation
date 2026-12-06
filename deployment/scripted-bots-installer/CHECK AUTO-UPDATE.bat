@echo off
rem 2026-12-02: shows the real state / last result of this PC's 'Scripted Bots Auto-Update' task and runs it once.
title Check Scripted Bots Auto-Update
py -3 "%~dp0check_auto_update.py"
echo.
pause
