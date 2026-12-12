@echo off
setlocal
cd /d "%~dp0"
title Hunter setup
echo.
echo  ===== Hunter setup =====
echo  This installs Python (if needed), ffmpeg, Deno and the app's libraries,
echo  then puts a Hunter shortcut on your desktop and in the Start menu.
echo.

where winget >nul 2>nul
if errorlevel 1 (
  echo  winget wasn't found. Install "App Installer" from the Microsoft Store, then run this again.
  pause
  exit /b 1
)

rem ---- Python -----------------------------------------------------------
set "PYEXE="
for %%V in (3.13 3.12 3.11 3.10) do (
  if not defined PYEXE (
    for /f "delims=" %%P in ('py -%%V -c "import sys;print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
  )
)
if not defined PYEXE (
  echo  [1/4] Installing Python 3.12...
  winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
  set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
) else (
  echo  [1/4] Python found: %PYEXE%
)
if not exist "%PYEXE%" (
  echo  Python didn't install correctly. Install it from python.org, then run this again.
  pause
  exit /b 1
)

rem ---- ffmpeg + Deno ----------------------------------------------------
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo  [2/4] Installing ffmpeg...
  winget install -e --id Gyan.FFmpeg --silent --accept-package-agreements --accept-source-agreements
) else (
  echo  [2/4] ffmpeg found.
)
where deno >nul 2>nul
if errorlevel 1 (
  echo  [3/4] Installing Deno ^(YouTube needs it^)...
  winget install -e --id DenoLand.Deno --silent --accept-package-agreements --accept-source-agreements
) else (
  echo  [3/4] Deno found.
)

rem ---- App libraries ----------------------------------------------------
echo  [4/4] Installing Hunter's libraries...
if not exist ".venv\Scripts\python.exe" "%PYEXE%" -m venv .venv
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet --upgrade -r requirements.txt
if errorlevel 1 (
  echo  Installing libraries failed. Check your internet connection and run this again.
  pause
  exit /b 1
)

rem ---- Make sure it all actually loads (an interrupted update can leave things half-installed) ----
".venv\Scripts\python.exe" -c "import PySide6.QtWidgets, yt_dlp, urllib3, requests, certifi" >nul 2>nul
if errorlevel 1 (
  echo  Some of Hunter's libraries are damaged - reinstalling them from scratch...
  ".venv\Scripts\python.exe" -m pip install --quiet --force-reinstall -r requirements.txt
  ".venv\Scripts\python.exe" -c "import PySide6.QtWidgets, yt_dlp, urllib3, requests, certifi"
  if errorlevel 1 (
    echo  Hunter's libraries still won't load. Delete the .venv folder inside the Hunter folder and run this again.
    pause
    exit /b 1
  )
)

echo  Installing the Hunter Bridge into Premiere Pro (for Ctrl+V pasting)...
".venv\Scripts\python.exe" -c "import premiere_link as l; print('  -> ' + l.install())"

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make_shortcut.ps1"

echo.
echo  Done! Open Hunter from the desktop shortcut or the Start menu.
echo  If Premiere Pro is open, restart it so it loads the Hunter Bridge.
echo  (If downloads complain about ffmpeg, restart your PC once so Windows picks it up.)
echo.
pause
