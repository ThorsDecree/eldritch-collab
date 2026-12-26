@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "ROOT=%~dp0"
set "VENV=%ROOT%.venv"
set "RUNTIME_PYTHON=%VENV%\Scripts\python.exe"
set "PREPARE_SCRIPT=%ROOT%tools\prepare_environment.py"
set "MCP_SOURCE=%ROOT%..\VESTIGIA_MCP_Server"
set "PREPARE_DISCORD="
cd /d "%ROOT%" || goto :failed

if /i "%~1"=="discord" set "PREPARE_DISCORD=--discord"
where py >nul 2>nul || goto :python_missing
py -3 "%PREPARE_SCRIPT%" --runtime-root "%ROOT%" --mcp-root "%MCP_SOURCE%" %PREPARE_DISCORD%
if errorlevel 1 goto :failed

if /i "%~1"=="--prepare" exit /b 0
if not "%~1"=="" goto :explicit_command
if not defined VESTIGIA_HOME if exist "%ROOT%.vestigia-last-home" set /p VESTIGIA_HOME=<"%ROOT%.vestigia-last-home"
if defined VESTIGIA_HOME (
  "%RUNTIME_PYTHON%" -I -m vestigia web --home "%VESTIGIA_HOME%"
) else (
  "%RUNTIME_PYTHON%" -I -m vestigia web
)
exit /b %errorlevel%

:explicit_command
"%RUNTIME_PYTHON%" -I -m vestigia %*
exit /b %errorlevel%

:python_missing
echo VESTIGIA needs Python 3.11 or newer with the Python Launcher enabled.
echo Install Python, then run this launcher again.
goto :failed

:failed
echo.
echo VESTIGIA could not finish environment preparation or startup.
if /i not "%~1"=="--prepare" pause
exit /b 1
