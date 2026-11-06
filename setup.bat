@echo off
setlocal
cd /d "%~dp0"
echo Preparing Gazette Admin Watch. Internet access is required.
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys; sys.exit(sys.version_info < (3,11))"
  if errorlevel 1 goto pythonmissing
  py -3 -m venv .venv
) else (
  python -c "import sys; sys.exit(sys.version_info < (3,11))"
  if errorlevel 1 goto pythonmissing
  python -m venv .venv
)
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m gazette_admin.windows setup
if errorlevel 1 goto failed
echo Setup finished.
pause
exit /b 0
:pythonmissing
echo Install Python 3.11 or newer from python.org and select Add Python to PATH.
pause
exit /b 1
:failed
echo Setup did not finish. See the error above and WINDOWS-GUIDE-ZH.md.
pause
exit /b 1
