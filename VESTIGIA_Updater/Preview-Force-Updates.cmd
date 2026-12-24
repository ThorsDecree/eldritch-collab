@echo off
setlocal
title VESTIGIA Force Update Preview
cd /d "%~dp0"
py -3 -u "%~dp0updater.py" --check --force %*
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
