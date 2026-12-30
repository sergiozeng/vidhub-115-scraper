@echo off
chcp 936 >nul
REM ============================================================
REM  MetaTube server (Windows) launcher
REM  Used by scheduled task "VidHubServer".
REM
REM  * Everything is relative to this script's own folder, so the
REM    whole package can be copied to any other PC as-is.
REM
REM  Proxy note:
REM    MetaTube queries several AV sources (JavBus / JavLibrary / FANZA / DMM).
REM    JavBus & JavLibrary need a proxy in CN, otherwise the whole
REM    /v1/movies/search request stalls until timeout.
REM    MetaTube itself uses cleanhttp.DefaultPooledClient() which ignores
REM    env proxy vars, so we only inject them when the proxy port is
REM    really listening - otherwise a dead proxy would break everything.
REM
REM  Port: default 8080, override with: start_metatube.bat 8081
REM ============================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8080"

REM ---- proxy (inject only when the port is alive) ----
set "PROXY_HOST=127.0.0.1"
set "PROXY_PORT=7897"
set "PROXY_STATE=DOWN"
netstat -ano -p tcp | findstr "%PROXY_HOST%:%PROXY_PORT%" | findstr "LISTENING" >nul 2>&1
if not errorlevel 1 set "PROXY_STATE=UP"
if /i "%PROXY_STATE%"=="UP" (
    set "HTTP_PROXY=http://%PROXY_HOST%:%PROXY_PORT%"
    set "HTTPS_PROXY=http://%PROXY_HOST%:%PROXY_PORT%"
    set "http_proxy=%HTTP_PROXY%"
    set "https_proxy=%HTTPS_PROXY%"
) else (
    set "HTTP_PROXY="
    set "HTTPS_PROXY="
    set "http_proxy="
    set "https_proxy="
)
set "NO_PROXY=127.0.0.1,localhost,::1"
set "no_proxy=%NO_PROXY%"

REM ---- database folder (relative to this script) ----
if not exist "%~dp0config" mkdir "%~dp0config"

REM ---- launch (DSN uses forward slashes to avoid SQLite URI escaping) ----
set "HERE=!CD!"
set "HERE_FS=!HERE:\=/!"
"%~dp0metatube-server-windows-amd64.exe" -bind 0.0.0.0 -port %PORT% -dsn "file:!HERE_FS!/config/metatube.db" -db-auto-migrate
