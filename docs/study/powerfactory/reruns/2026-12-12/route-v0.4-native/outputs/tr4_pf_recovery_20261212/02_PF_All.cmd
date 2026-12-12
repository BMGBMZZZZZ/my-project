@echo off
setlocal
set "POWERSHELL_TELEMETRY_OPTOUT=1"
set "DOTNET_CLI_TELEMETRY_OPTOUT=1"
set "PY=%USERPROFILE%\AppData\Local\Programs\Python\Python310\python.exe"
if not exist "%PY%" (
  echo Python 3.10 was not found. No PowerFactory process started.
  pause
  exit /b 2
)
echo TR4 PF 2024 local verification - all
echo The runner checks inputs and occupancy before opening a new workspace.
echo No default project or installation settings will be changed.
"%PY%" -I -B "%~dp0pf_start.py" all
set "RC=%ERRORLEVEL%"
echo Exit status %RC%. See the latest folder in "%~dp0runs"
pause
exit /b %RC%
