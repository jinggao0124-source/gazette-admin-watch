@echo off
cd /d "%~dp0"
echo This registers an hourly check for your Windows account.
echo Downloads run only during 21:00-07:00 UK time, while you are logged in.
echo History resumes nightly; after that, new notices are checked weekly.
choice /m "Install or replace this folder's scheduled task"
if errorlevel 2 exit /b
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows-task.ps1" -Action Install
pause
