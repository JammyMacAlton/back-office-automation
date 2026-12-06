@echo off
setlocal EnableExtensions
title Command Center Launcher

set "HUB=%~dp0"
set "HUB=%HUB:~0,-1%"
set "EXE=%HUB%\dist\Command Center\Command Center.exe"
set "FLAG=%HUB%\dist\Command Center\shutdown.flag"
set "ACTIVATE=%HUB%\_internal\dev\activate_or_start_cc.ps1"
set "WATCH=%HUB%\_internal\dev\watch_shutdown.ps1"
set "INSTALLER=%HUB%\_internal\dev\install_watcher_startup.ps1"

if exist "%FLAG%" (
    echo.
    echo Command Center is stopped by admin.
    echo Wait until ADMIN - ALLOW LAUNCHES.bat is run, then try again.
    echo.
    pause
    exit /b 1
)

if not exist "%EXE%" (
    echo.
    echo Command Center.exe not found:
    echo   %EXE%
    echo.
    echo If OneDrive is still syncing, right-click the hub folder and choose
    echo "Always keep on this device", then try again.
    echo.
    pause
    exit /b 1
)

if exist "%ACTIVATE%" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ACTIVATE%" -ExePath "%EXE%"
    if not errorlevel 1 (
        echo.
        echo Command Center is already open. Check your taskbar if you do not see it.
        ping -n 3 127.0.0.1 >nul
        exit /b 0
    )
)

echo.
echo Starting Command Center...
echo %EXE%
echo.
start "" "%EXE%"
if exist "%WATCH%" (
    start "" /min powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%WATCH%" -ExePath "%EXE%" -FlagPath "%FLAG%"
)
REM Keep the watcher alive across reboots: the launcher-started one dies with
REM the session, which would silently drop this PC off ADMIN - OPEN ALL.
if exist "%INSTALLER%" (
    powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%INSTALLER%" -ExePath "%EXE%" -FlagPath "%FLAG%" -WatchPath "%WATCH%"
)
ping -n 2 127.0.0.1 >nul
exit /b 0