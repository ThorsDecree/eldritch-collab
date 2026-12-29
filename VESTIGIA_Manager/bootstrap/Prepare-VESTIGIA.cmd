@echo off
setlocal
title VESTIGIA Prerequisite Preparation
where powershell.exe >nul 2>&1
if errorlevel 1 (
  echo Windows PowerShell was not found. No prerequisites were changed.
  pause
  exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Prepare-VESTIGIA.ps1"
set "PREPARE_EXIT=%ERRORLEVEL%"
if not "%PREPARE_EXIT%"=="0" (
  echo Preparation needs attention. Review the message above, then rerun this file.
  pause
)
exit /b %PREPARE_EXIT%
