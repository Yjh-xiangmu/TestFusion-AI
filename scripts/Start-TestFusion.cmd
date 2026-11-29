@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-TestFusion.ps1" %*
set "TF_EXIT=%ERRORLEVEL%"
if not "%TF_EXIT%"=="0" pause
exit /b %TF_EXIT%
