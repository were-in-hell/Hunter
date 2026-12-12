#!/bin/bash
# Hunter setup for macOS. Double-click this file (first time: right-click > Open).
cd "$(dirname "$0")"
echo
echo " ===== Hunter setup ====="
echo " This installs Homebrew (if needed), Python, ffmpeg, Deno and the app's libraries,"
echo " then puts Hunter in your Applications folder."
echo

# ---- Homebrew ----------------------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    [ -x "$b" ] && eval "$("$b" shellenv)"
  done
fi
if ! command -v brew >/dev/null 2>&1; then
  echo " [1/4] Installing Homebrew (it will ask for your Mac password)..."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || {
    echo " Homebrew didn't install. See https://brew.sh then run this again."; read -n1 -p " Press a key..."; exit 1; }
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    [ -x "$b" ] && eval "$("$b" shellenv)"
  done
else
  echo " [1/4] Homebrew found."
fi

# ---- Python, ffmpeg, Deno ----------------------------------------------
echo " [2/4] Installing Python, ffmpeg and Deno (skips what you already have)..."
brew install python@3.12 ffmpeg deno >/dev/null || brew install python@3.12 ffmpeg deno
PY="$(brew --prefix python@3.12)/bin/python3.12"
if [ ! -x "$PY" ]; then
  echo " Python didn't install correctly. Run 'brew install python@3.12' and try again."
  read -n1 -p " Press a key..."; exit 1
fi

# ---- App libraries -----------------------------------------------------
echo " [3/4] Installing Hunter's libraries..."
[ -x .venv/bin/python3 ] || "$PY" -m venv .venv
.venv/bin/python3 -m pip install --quiet --upgrade pip
if ! .venv/bin/python3 -m pip install --quiet --upgrade -r requirements.txt; then
  echo " Installing libraries failed. Check your internet connection and run this again."
  read -n1 -p " Press a key..."; exit 1
fi
# Make sure it all actually loads (an interrupted update can leave things half-installed).
if ! .venv/bin/python3 -c "import PySide6.QtWidgets, yt_dlp, urllib3, requests, certifi" 2>/dev/null; then
  echo " Some of Hunter's libraries are damaged - reinstalling them from scratch..."
  .venv/bin/python3 -m pip install --quiet --force-reinstall -r requirements.txt
fi

echo " [4/4] Installing the Hunter Bridge into Premiere Pro and making Hunter.app..."
.venv/bin/python3 -c "import premiere_link as l; print('  -> ' + l.install())"
.venv/bin/python3 make_mac_app.py
chmod +x Hunter.command 2>/dev/null

echo
echo " Done! Open Hunter from your Applications folder (in your home folder) or Launchpad."
echo " First launch: macOS will ask to let Hunter use Accessibility — allow it so Cmd+V pasting"
echo " into Premiere works (System Settings > Privacy & Security > Accessibility)."
echo " If Premiere Pro is open, restart it so it loads the Hunter Bridge."
echo
read -n1 -p " Press a key to close..."
