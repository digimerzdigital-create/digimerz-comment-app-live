@echo off
cd /d "%~dp0"
title DIGIMERZ ^| Media ^& Technologies
where py >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo Then open this file again.
  pause
  exit /b 1
)
if not exist .env copy .env.example .env >nul
if not exist .venv py -3 -m venv .venv
echo Getting ready. The first time can take a few minutes...
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo Setup failed. Check your internet connection and try again.
  pause
  exit /b 1
)
set OPEN_BROWSER=1
echo Keep this window open while you use DIGIMERZ ^| Media ^& Technologies. Close it to stop.
.venv\Scripts\python.exe app.py
pause
