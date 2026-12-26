#!/bin/bash
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null; then
  echo "Python is not installed. Get it from https://www.python.org/downloads/ and open this file again."
  exit 1
fi
[ -f .env ] || cp .env.example .env
[ -d .venv ] || python3 -m venv .venv
echo "Getting ready. The first time can take a few minutes..."
.venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt || { echo "Setup failed. Check your internet connection."; exit 1; }
echo "Keep this window open while you use DIGIMERZ | Media & Technologies. Close it to stop."
OPEN_BROWSER=1 .venv/bin/python app.py
