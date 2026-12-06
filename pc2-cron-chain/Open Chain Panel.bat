@echo off
rem Opens the PC2 Cron Chain control panel - v5 redesign (panel_redesign_v5\panel.py; it reads this folder's status/log/config files).
rem 2026-10-21 switched from the old panel.py (backup: Open Chain Panel.bat.bak_20261021_v5). Only one v5 panel can be open at a time.
cd /d "%~dp0panel_redesign_v5"
start "" pyw -3 panel.py
