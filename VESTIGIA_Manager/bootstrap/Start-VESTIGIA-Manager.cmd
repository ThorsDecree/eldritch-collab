@echo off
setlocal
title VESTIGIA Manager Bootstrap

where powershell.exe >nul 2>&1
if errorlevel 1 (
  echo Windows PowerShell could not be found. No Manager files were changed.
  echo Install or repair Windows PowerShell, then run this bootstrap again.
  echo.
  pause
  exit /b 1
)

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Bootstrap-VESTIGIA-Manager.ps1"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo.
  echo The bootstrap stopped. Review the saved receipt and next step under:
  echo %LOCALAPPDATA%\VESTIGIA\ManagerBootstrap
  echo.
  pause
)
exit /b %RESULT%
