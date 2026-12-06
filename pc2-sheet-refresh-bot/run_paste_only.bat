@echo off
setlocal
cd /d "%~dp0"
py -3 run.py --mode full --paste-only
set RC=%ERRORLEVEL%
echo.
if %RC% NEQ 0 (
  echo *** FAILED exit=%RC% — see logs folder for details ***
  echo Press any key to close...
  pause >nul
) else (
  echo *** SUCCESS ***
  echo Press any key to close...
  pause >nul
)
exit /b %RC%
