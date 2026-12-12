#!/bin/bash
# Starts Hunter from this folder (the Hunter app in Applications does the same thing).
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python3 ]; then echo "Run setup.command first."; read -n1; exit 1; fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
exec .venv/bin/python3 slice_app.py
