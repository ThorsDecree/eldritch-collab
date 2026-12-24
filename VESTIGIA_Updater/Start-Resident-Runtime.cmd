@echo off
setlocal
title VESTIGIA - Resident Runtime
set "HOME_DIR=C:\VESTIGIA\Residents\Resident\home"
set "RUNTIME_DIR=C:\VESTIGIA\Residents\Resident\VESTIGIA_Runtime"
if not exist "%HOME_DIR%\home.yaml" (
  echo Resident Home not found: %HOME_DIR%
  exit /b 1
)
cd /d "%RUNTIME_DIR%"
".\.venv\Scripts\python.exe" -m vestigia run "%HOME_DIR%" --env-file ".\.env"
exit /b %ERRORLEVEL%
