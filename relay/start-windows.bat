@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem Windows launcher for the relay. Zero deps, reads relay.env (never committed).
rem
rem Why a launcher at all: the shell here is PS 5.1, where
rem "KEY=value node relay.js" is not valid syntax - the env vars would be
rem silently dropped and the relay would start with empty keys.
rem
rem relay.env MUST be saved with CRLF line endings. A LF-only file makes
rem for /f swallow the first data line (measured: UPSTREAM_KEY disappeared
rem while every later line loaded), and the relay then starts with no key.

if not exist "relay.env" goto :noenv

for /f "usebackq eol=# tokens=1,* delims==" %%A in ("relay.env") do (
  set "_k=%%~A"
  set "_v=%%~B"
  if not "!_k!"=="" set "!_k!=!_v!"
)

if not defined UPSTREAM_KEY echo [relay] WARN: UPSTREAM_KEY is empty - every request will 500. If relay.env has it, that file is probably LF; save it as CRLF.
if not defined SHARED_KEY echo [relay] WARN: SHARED_KEY is empty - every device will get 401.
if not defined ADMIN_TOKEN echo [relay] WARN: ADMIN_TOKEN is empty - do not expose this port to the internet.
if not defined PORT set "PORT=8021"
if not defined HOST set "HOST=0.0.0.0"

if not exist "apk" mkdir "apk"

echo [relay] dir      !CD!
echo [relay] port     !PORT!   auth !AUTH_MODE!   daily !DAILY_LIMIT!
echo [relay] apk dir  !CD!\apk
if defined GH_REPO echo [relay] update   auto-sync from !GH_REPO! every !UPDATE_SYNC_MIN! min
if not defined GH_REPO echo [relay] update   local apk dir only (GH_REPO not set)
if defined ADMIN_TOKEN echo [relay] admin    http://127.0.0.1:!PORT!/admin?token=...
echo [relay] check    curl http://127.0.0.1:!PORT!/healthz
echo [relay] stop     Ctrl+C in this window
echo.

if not defined OPEN_ADMIN set "OPEN_ADMIN=1"

node relay.js
set "RC=%ERRORLEVEL%"
echo.
echo [relay] node exited with code %RC%
pause
exit /b %RC%

:noenv
echo [relay] relay.env not found.
echo [relay]   copy relay.env.example relay.env
echo [relay]   then fill in UPSTREAM_KEY / SHARED_KEY / ADMIN_TOKEN
echo [relay]   keep the CRLF line endings (Windows), not LF.
pause
exit /b 1
