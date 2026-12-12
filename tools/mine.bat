@echo off
rem Mine persona corpus from exported chat logs.
rem Put the txt exported by the app into dumps\logs\ then double click this file.
chcp 65001 >nul 2>nul
cd /d "%~dp0.."
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found in PATH. Install Python 3.8+ first.
  pause
  exit /b 1
)
if not exist dumps\logs (
  mkdir dumps\logs
  echo Created dumps\logs
  echo Export chat log on the phone: Settings -^> Export as txt, then copy the file here.
  pause
  exit /b 0
)
python tools\mine_corpus.py %*
echo.
pause
