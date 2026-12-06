@echo off
setlocal
cd /d "%~dp0source"

where py >nul 2>&1 && (
  py -3 gui.py
  goto :eof
)

where python >nul 2>&1 && (
  python gui.py
  goto :eof
)

echo Python not found. Install Python 3 and retry.
pause
