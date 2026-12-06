@echo off
rem PC2 Cron Chain - MAIN chain, task 'PC2 Cron Chain' (5:05 AM every day Mon-Sun since 2026-10-22, was 7:30 AM; first waits while Clark Kent / the Notes Scraper are active - NOT for S.D.I.R: S.D.I.R keeps 8:00 AM and waits for the chain): refresh -> PrivateCompany2 Collection Cron -> refresh -> Auth Inhouse Cron
rem (Auth Cron Bot) -> refresh -> Auth Cron. Bot starts are PRACTICE until config.json "real_start" AND the bot's "real_start" are true;
rem Auth Inhouse also needs main_chain.steps.auth_inhouse_cron.real_start. --unattended: nobody at the PC, so no open-ended pause.
rem For Task Scheduler: no pause, exits with the chain's exit code (0 = PASS).
rem 2026-10-23 review fix #10: keep what the window shows (a crash before the chain's own log exists) in logs\chain_console.txt
rem 2026-10-23 harden: chain_console.txt is capped (over 5 MB it is moved to chain_console.prev.txt, one old copy kept), and if
rem the file cannot be opened (held by OneDrive / antivirus, folder missing) the chain still starts - just without the console copy.
rem The chain is started exactly once on every path.
setlocal
cd /d "%~dp0"
set "PC2LOGDIR=%~dp0logs"
set "PC2CONSOLE=%PC2LOGDIR%\chain_console.txt"
if not exist "%PC2LOGDIR%\" mkdir "%PC2LOGDIR%" >nul 2>&1
if exist "%PC2CONSOLE%" for %%F in ("%PC2CONSOLE%") do if %%~zF GTR 5242880 move /y "%PC2CONSOLE%" "%PC2LOGDIR%\chain_console.prev.txt" >nul 2>&1
set "PC2CON_OK=0"
(type nul >> "%PC2CONSOLE%") >nul 2>&1 && set "PC2CON_OK=1"
if "%PC2CON_OK%"=="1" goto with_console
py -3 chain.py --unattended %*
exit /b %ERRORLEVEL%
:with_console
py -3 chain.py --unattended %* >> "%PC2CONSOLE%" 2>&1
exit /b %ERRORLEVEL%
