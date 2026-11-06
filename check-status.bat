@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" goto missing
".venv\Scripts\python.exe" -m gazette_admin.windows status
pause
exit /b
:missing
echo Please run setup.bat first.
pause
