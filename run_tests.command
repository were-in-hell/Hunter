#!/bin/bash
# Runs Hunter's self-checks (about 2 minutes). Nothing here touches your settings or downloads.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python3 ]; then echo "Run setup.command first."; read -n1; exit 1; fi
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if .venv/bin/python3 -W ignore -m unittest discover -s tests; then echo; echo "ALL CHECKS PASSED."; else echo; echo "SOME CHECKS FAILED - see above."; fi
read -n1 -p "Press any key to close."
