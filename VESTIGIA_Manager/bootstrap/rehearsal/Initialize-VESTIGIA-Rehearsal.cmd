@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0Initialize-VESTIGIA-Rehearsal.ps1" -BundlePath "%~dp0VESTIGIA-Manager-Bootstrap.zip" -ReceiptPath "C:\VESTIGIA-Rehearsal\Evidence\windows-rehearsal-receipt.json" -EnvironmentKind "windows_sandbox"
if errorlevel 1 (
  echo Verification failed. Do not start the bootstrap from this artifact.
  pause
  exit /b 1
)
echo Artifact integrity and same-run provenance verified; the new receipt path is shown above.
echo Any existing evidence receipt is preserved; a numbered filename is used when needed.
exit /b 0
