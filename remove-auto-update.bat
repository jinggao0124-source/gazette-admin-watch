@echo off
cd /d "%~dp0"
choice /m "Remove this folder's automatic update task"
if errorlevel 2 exit /b
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows-task.ps1" -Action Remove
pause
