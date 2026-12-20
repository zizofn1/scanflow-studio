@echo off
setlocal
title ScanFlow Studio Launcher
cd /d "%~dp0"

set "PY=python"
if exist "ocr-env\Scripts\python.exe" set "PY=ocr-env\Scripts\python.exe"

set "PROFILE="
set "SLOTS="
set "DEV_MODE=0"
set "EXPECT_SLOTS=0"

for %%A in (%*) do call :PARSE_ARG "%%~A"

echo ==================================================
echo   ScanFlow Studio v3 - Local Pipeline
echo ==================================================
echo Using Python: %PY%
if not "%PROFILE%"=="" echo CLI Profile override: %PROFILE%
if not "%SLOTS%"=="" echo CLI Slots override: %SLOTS%
if "%DEV_MODE%"=="1" echo Auto-reload: ON

where llama-server >nul 2>&1
if errorlevel 1 (
    echo [WARN] llama-server was not found in PATH. Translation LLM will not auto-start.
)

call :KILL_PORT 8000
call :KILL_PORT 8080

for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -match '^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)' -and $_.InterfaceAlias -notmatch 'Loopback|vEthernet|Virtual' } | Select-Object -First 1).IPAddress; if ($ip) { $ip }"`) do echo LAN URL: http://%%I:8000/

echo.
echo Starting ScanFlow Studio on http://127.0.0.1:8000/ ...
echo Usage: start_studio.bat [turbo^|q8^|quality] [--slots 2^|4^|6] [--dev]
echo Press Ctrl+C or close this window to stop both Backend and LLM cleanly.
echo.

REM Open browser once after backend responds on /api/health (never re-opens on restart)
start "" /B powershell -NoProfile -WindowStyle Hidden -Command "$ok=$false; for($i=0;$i -lt 60;$i++){ try { $r=Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:8000/api/health' -TimeoutSec 1; if($r.StatusCode -eq 200){ $ok=$true; break } } catch {}; Start-Sleep -Milliseconds 500 }; if($ok){ Start-Process 'http://127.0.0.1:8000/' }"

set "RUN_ARGS="
if not "%PROFILE%"=="" set "RUN_ARGS=%RUN_ARGS% --profile %PROFILE%"
if not "%SLOTS%"=="" set "RUN_ARGS=%RUN_ARGS% --slots %SLOTS%"
if "%DEV_MODE%"=="1" set "RUN_ARGS=%RUN_ARGS% --dev"

set "SCANFLOW_SUPERVISED=1"
set "SCANFLOW_RELOAD=%DEV_MODE%"

:RUN_LOOP
"%PY%" scraper_bridge.py%RUN_ARGS%
set "EXIT_CODE=%ERRORLEVEL%"

if "%EXIT_CODE%"=="42" (
    echo.
    echo [RESTART] Restarting ScanFlow Studio with updated settings...
    echo.
    set "RUN_ARGS="
    if "%DEV_MODE%"=="1" set "RUN_ARGS= --dev"
    timeout /t 1 /nobreak >nul
    goto :RUN_LOOP
)

call :KILL_PORT 8080
echo.
echo ScanFlow Studio stopped (exit code %EXIT_CODE%).
endlocal & exit /b %EXIT_CODE%

:PARSE_ARG
set "ARG=%~1"
if "%EXPECT_SLOTS%"=="1" (
    set "EXPECT_SLOTS=0"
    if "%ARG%"=="2" set "SLOTS=2"
    if "%ARG%"=="4" set "SLOTS=4"
    if "%ARG%"=="6" set "SLOTS=6"
    exit /b 0
)
if /I "%ARG%"=="--dev" (
    set "DEV_MODE=1"
) else if /I "%ARG%"=="--slots" (
    set "EXPECT_SLOTS=1"
) else if /I "%ARG%"=="turbo" (
    set "PROFILE=turbo"
) else if /I "%ARG%"=="q8" (
    set "PROFILE=q8"
) else if /I "%ARG%"=="quality" (
    set "PROFILE=quality"
)
exit /b 0

:KILL_PORT
set "TARGET_PORT=%~1"
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":%TARGET_PORT% .*LISTENING"') do (
    if not "%%P"=="0" (
        echo [CLEANUP] Stopping stale process on port %TARGET_PORT% ^(PID %%P^)...
        taskkill /F /T /PID %%P >nul 2>&1
    )
)
exit /b 0
