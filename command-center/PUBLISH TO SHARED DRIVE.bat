@echo off
title Publish Command Center to Shared Drive
cd /d "%~dp0"
call "%~dp0_internal\dev\DEPLOY_SHARED_DRIVE.bat"
exit /b %ERRORLEVEL%
