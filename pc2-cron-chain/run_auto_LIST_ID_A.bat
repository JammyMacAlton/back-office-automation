@echo off
rem Visible launcher for the LIST_ID_A Delinquent Dialer auto-send.
rem Examples:
rem   run_auto_LIST_ID_A.bat --check-only
rem   run_auto_LIST_ID_A.bat --no-email
rem A scheduled run uses run_auto_LIST_ID_A_hidden.vbs (no window) instead.
setlocal
cd /d "%~dp0"
py -3 auto_LIST_ID_A.py %*
exit /b %ERRORLEVEL%
