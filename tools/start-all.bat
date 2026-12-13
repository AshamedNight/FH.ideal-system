@echo off
setlocal EnableExtensions
rem ==========================================================================
rem  AutoReply stack launcher: gateway + portal (public door) + relay (internal).
rem
rem  One double-click / one Ctrl+Shift+B:
rem    [1] wb2api gateway on 7863  -> upstream pool
rem    [2] wb-portal   on 8787     -> models, keys, quota, admin page (public)
rem    [3] relay       on 8021     -> device ledger, heartbeat, version update
rem    [4] open the portal admin page with its token already in the URL
rem
rem  Why portal is the public door: the tunnel is pinned to 8787 and the portal
rem  is what issues keys and counts usage. relay only listens on this machine;
rem  portal forwards /v1/beat, /v1/incident and /v1/update* to it. Phones then
rem  need exactly ONE address and ONE credential.
rem
rem  Every step checks the port first and skips if something is already
rem  listening: running this twice must not kill a working stack. (The old
rem  wb-portal start-all.bat killed 7863/8787 first, and when the gateway then
rem  failed to come back, models died while /api/health still said ok.)
rem
rem  ASCII only + CRLF: cmd mangles UTF-8, and an LF-only .bat splits `for /f`
rem  bodies. Same rule as relay/relay.env.
rem ==========================================================================

set "ROOT=%~dp0.."
set "RELAY=%ROOT%\relay"
if not defined PORTAL_DIR set "PORTAL_DIR=D:\wb-portal"
if not defined GATEWAY_DIR set "GATEWAY_DIR=D:\wb2api"

echo.
echo ==========================================
echo   AutoReply: gateway 7863 + portal 8787 + relay 8021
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
    pause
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

rem ---- [1] gateway 7863 -----------------------------------------------------
call :portup 7863
if errorlevel 1 (
  if exist "%GATEWAY_DIR%\wb2api.exe" (
    echo [1/4] gateway 7863 ... %GATEWAY_DIR%
    start "wb2api-7863" /d "%GATEWAY_DIR%" cmd /k "wb2api.exe"
  ) else (
    echo [1/4] gateway SKIPPED: %GATEWAY_DIR%\wb2api.exe not found.
  )
) else (
  echo [1/4] gateway 7863 already running.
)

rem ---- [2] portal 8787 ------------------------------------------------------
call :portup 8787
if errorlevel 1 (
  if exist "%PORTAL_DIR%\server.js" (
    echo [2/4] portal 8787 ... %PORTAL_DIR%
    start "wb-portal-8787" /d "%PORTAL_DIR%" cmd /k "run-portal.bat"
  ) else (
    echo [2/4] portal SKIPPED: %PORTAL_DIR%\server.js not found.
  )
) else (
  echo [2/4] portal 8787 already running.
)

rem ---- [3] relay 8021 -------------------------------------------------------
call :portup 8021
if errorlevel 1 (
  rem OPEN_ADMIN=0: do not pop a second tab. Portal admin is the one we open;
  rem relay's own panel stays reachable at http://127.0.0.1:8021/admin.
  echo [3/4] relay 8021 ...
  set "OPEN_ADMIN=0"
  start "relay-8021" /d "%RELAY%" cmd /k "start-windows.bat"
) else (
  echo [3/4] relay 8021 already running.
)

rem ---- [4] admin page -------------------------------------------------------
echo [4/4] waiting for services, then opening the admin page ...
timeout /t 8 /nobreak >nul

call :portup 7863
if errorlevel 1 (
  echo [warn] gateway 7863 is NOT listening - models will fail.
  echo        A blocked wb2api.exe is the usual cause: start it by hand once,
  echo        then this launcher keeps finding it.
)

call :portup 8021
if errorlevel 1 echo [warn] relay 8021 is NOT listening - heartbeat/update will fail.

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
echo  Keep the windows open; Ctrl+C there stops that half.
echo ==========================================
echo.

:end
exit /b 0

rem Exit code 0 when the port has a LISTENING socket, 1 when it does not.
:portup
netstat -ano | findstr ":%~1" | findstr "LISTENING" >nul
exit /b %errorlevel%
