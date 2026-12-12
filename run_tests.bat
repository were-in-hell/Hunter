@echo off
rem Runs Hunter's self-checks (about 2 minutes). Nothing here touches your settings or downloads.
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Run setup.bat first.
  pause
  exit /b 1
)
cd /d "%~dp0"
".venv\Scripts\python.exe" -W ignore -m unittest discover -s tests
set RC=%errorlevel%
echo.
if not "%RC%"=="0" (echo SOME CHECKS FAILED - see above.) else (echo ALL CHECKS PASSED.)
pause
