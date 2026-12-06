@echo off
rem 2026-12-02 (Owner, step 3): points this PC's 'Scripted Bots Auto-Update' task (logon + 3:30 AM, and the "Update now"
rem button on Owner's PC) at the network copy on Owner's PC instead of OneDrive. Backs the task up first. Run as Ops Lead.
title Point Scripted Bots Auto-Update at the network copy
pushd "%~dp0"
py -3 "%~dp0point_auto_update_at_network.py"
popd
echo.
pause
