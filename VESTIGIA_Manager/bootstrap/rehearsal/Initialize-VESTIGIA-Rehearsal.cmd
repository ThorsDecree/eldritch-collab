@echo off
setlocal
set "EXPECTED_SOURCE_COMMIT="
set /p EXPECTED_SOURCE_COMMIT=Paste the full source commit from the successful Runtime CI run on main: 
if not defined EXPECTED_SOURCE_COMMIT (
  echo A full source commit is required to verify this artifact.
  pause
  exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Initialize-VESTIGIA-Rehearsal.ps1" -BundlePath "%~dp0VESTIGIA-Manager-Bootstrap.zip" -ExpectedSourceCommit "%EXPECTED_SOURCE_COMMIT%" -ReceiptPath "C:\VESTIGIA-Rehearsal\Evidence\windows-rehearsal-receipt.json" -EnvironmentKind "windows_sandbox"
if errorlevel 1 (
  echo Verification failed. Do not start the bootstrap from this artifact.
  pause
  exit /b 1
)
echo Verified artifact and created the blank path-free field receipt.
exit /b 0
