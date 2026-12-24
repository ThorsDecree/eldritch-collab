@echo off
setlocal
title VESTIGIA Update Preview
cd /d "%~dp0"
py -3 -u "%~dp0updater.py" --check
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
