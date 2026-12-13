@echo off
setlocal EnableExtensions
rem ==========================================================================
rem  AutoReply stack launcher: portal (public door) + relay (internal).
rem
rem  One double-click / one Ctrl+Shift+B:
rem    [1] wb-portal on 8787  -> models, keys, quota, admin page
rem    [2] relay   on 8021    -> device ledger, heartbeat, version update
rem    [3] open the portal admin page with its token already in the URL
rem
rem  Why portal is the public door: the cpolar tunnel is pinned to 8787 and the
rem  portal is the thing that issues keys and counts usage. relay only listens
rem  on this machine; portal forwards /v1/beat, /v1/incident and /v1/update*
rem  to it, so phones need exactly one address and one credential.
rem
rem  ASCII only + CRLF: cmd mangles UTF-8 and an LF-only .bat splits `for /f`
rem  bodies (see tools/README notes in the repo memory).
rem ==========================================================================

set "ROOT=%~dp0.."
set "RELAY=%ROOT%\relay"
if not defined PORTAL_DIR set "PORTAL_DIR=D:\wb-portal"

echo.
echo ==========================================
echo   AutoReply: portal 8787 + relay 8021
echo ==========================================
echo.

where node >nul 2>&1
if errorlevel 1 (
  echo [ERROR] node.exe is not in PATH. Install Node 18+ first.
  pause
  goto :end
)

if not exist "%RELAY%\relay.env" (
  if not exist "%RELAY%\relay.env.example" (
    echo [ERROR] %RELAY%\relay.env is missing.
    goto :end
  )
  copy /y "%RELAY%\relay.env.example" "%RELAY%\relay.env" >nul
  echo [ERROR] relay.env did not exist, created it from the example.
  echo         Fill UPSTREAM_KEY / SHARED_KEY in:
  echo         %RELAY%\relay.env
  echo         then run this again.
  pause
  goto :end
)

rem ---- [1] portal -----------------------------------------------------------
if exist "%PORTAL_DIR%\server.js" (
  echo [1/3] portal 8787 ... %PORTAL_DIR%
  start "wb-portal-8787" /d "%PORTAL_DIR%" cmd /k "start-all.bat"
) else (
  echo [1/3] portal SKIPPED: %PORTAL_DIR%\server.js not found.
  echo       Models will not work; heartbeat/update still go to relay directly.
)

rem ---- [2] relay ------------------------------------------------------------
rem OPEN_ADMIN=0: do not pop a second tab. The portal admin is the one we open,
rem and relay's own panel is still reachable at http://127.0.0.1:8021/admin.
echo [2/3] relay 8021 ...
set "OPEN_ADMIN=0"
start "relay-8021" /d "%RELAY%" cmd /k "start-windows.bat"

rem ---- [3] admin page -------------------------------------------------------
echo [3/3] waiting for portal, then opening the admin page ...
timeout /t 8 /nobreak >nul

set "TOKEN="
if exist "%PORTAL_DIR%\data\admin-token.txt" set /p TOKEN=<"%PORTAL_DIR%\data\admin-token.txt"
if defined TOKEN (
  start "" "http://127.0.0.1:8787/admin?token=%TOKEN%"
) else (
  start "" "http://127.0.0.1:8787/"
)

echo.
echo ==========================================
echo  Admin    : http://127.0.0.1:8787/admin
echo  API base : http://^<this-PC-LAN-IP^>:8787/v1
echo  Relay    : http://127.0.0.1:8021  (internal only)
echo.
echo  Phones use ONE address (the tunnel) + ONE key.
echo  Keep both console windows open; Ctrl+C there stops that half.
echo ==========================================
echo.

:end
exit /b 0
