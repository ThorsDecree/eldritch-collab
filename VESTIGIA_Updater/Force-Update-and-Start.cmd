@echo off
setlocal
title VESTIGIA Force Update and Start
cd /d "%~dp0"
py -3 -u "%~dp0updater.py" --force %*
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" echo One or more steps did not complete. Review the messages above.
pause
exit /b %RESULT%
