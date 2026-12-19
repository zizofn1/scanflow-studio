@echo off
setlocal enabledelayedexpansion
title ScanFlow Studio Launcher
cd /d "%~dp0"

set "PY=python"
if exist "ocr-env\Scripts\python.exe" set "PY=ocr-env\Scripts\python.exe"

REM Parse arguments: profile (turbo | quality | q8) and optional --dev flag
set "PROFILE="
set "DEV_MODE=0"
for %%A in (%*) do (
    if /I "%%~A"=="--dev" (
        set "DEV_MODE=1"
    ) else if /I "%%~A"=="turbo" (
        set "PROFILE=turbo"
    ) else if /I "%%~A"=="quality" (
        set "PROFILE=quality"
    ) else if /I "%%~A"=="q8" (
        set "PROFILE=q8"
    )
)

REM If no profile argument passed, read llm_profile from data\settings.json (fallback: turbo)
if "%PROFILE%"=="" (
    if exist "data\settings.json" (
        for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "try { $s = Get-Content -Raw 'data\settings.json' | ConvertFrom-Json; if ($s.llm_profile) { $s.llm_profile.ToString().ToLower() } else { 'turbo' } } catch { 'turbo' }"`) do set "PROFILE=%%P"
    )
)
if "%PROFILE%"=="" set "PROFILE=turbo"

REM Select GGUF model based on resolved profile
set "MODEL_PATH="
if /I "%PROFILE%"=="quality" (
    if exist "models\Hy-MT3-7B-MangaAR-Q4_K_M.gguf" set "MODEL_PATH=models\Hy-MT3-7B-MangaAR-Q4_K_M.gguf"
) else if /I "%PROFILE%"=="q8" (
    if exist "models\Hy-MT3-1.8B-MangaAR-Q8_0.gguf" set "MODEL_PATH=models\Hy-MT3-1.8B-MangaAR-Q8_0.gguf"
) else (
    if exist "models\Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf" set "MODEL_PATH=models\Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf"
)
if "%MODEL_PATH%"=="" (
    if exist "models\Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf" (
        set "MODEL_PATH=models\Hy-MT3-1.8B-MangaAR-Q4_K_M.gguf"
    ) else if exist "models\Hy-MT3-1.8B-MangaAR-Q8_0.gguf" (
        set "MODEL_PATH=models\Hy-MT3-1.8B-MangaAR-Q8_0.gguf"
    ) else if exist "models\Hy-MT3-7B-MangaAR-Q4_K_M.gguf" (
        set "MODEL_PATH=models\Hy-MT3-7B-MangaAR-Q4_K_M.gguf"
    )
)

echo ==================================================
echo   ScanFlow Studio v3 - Local Pipeline (%PROFILE%)
echo ==================================================
echo Using Python: %PY%
echo Profile: %PROFILE%

REM Check if llama-server is already running on 8080
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8080/health -TimeoutSec 1; exit 0 } catch { exit 1 }"
if %errorlevel% neq 0 (
    if not "%MODEL_PATH%"=="" (
        echo [LLM] Starting llama-server on Intel Graphics Vulkan ^(%MODEL_PATH%, 2 parallel slots^)...
        start "ScanFlow LLM Server" /MIN /LOW llama-server -m "%MODEL_PATH%" -ngl 99 -t 2 -fa on -ctk q8_0 -ctv q8_0 -c 3072 -np 2 -b 256 -ub 256 -cb --port 8080
    ) else (
        echo [WARN] No GGUF model found in models\ folder. Start llama-server manually on port 8080.
    )
) else (
    echo [OK] llama-server is already ONLINE on port 8080.
)

REM Kill any stale process listening on port 8000 by PID via netstat -ano
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":8000 .*LISTENING"') do (
    if not "%%P"=="0" (
        echo [CLEANUP] Stopping stale process on port 8000 ^(PID %%P^)...
        taskkill /F /PID %%P >nul 2>&1
    )
)

set "SCANFLOW_RELOAD=0"
set "RELOAD_FLAG="
set "RELOAD_LABEL=OFF"
if "%DEV_MODE%"=="1" (
    set "SCANFLOW_RELOAD=1"
    set "RELOAD_FLAG=--dev"
    set "RELOAD_LABEL=ON"
)

echo.
echo Starting ScanFlow Studio Backend (auto-reload %RELOAD_LABEL%) on http://127.0.0.1:8000/ ...
start "ScanFlow Backend" /B "%PY%" scraper_bridge.py %RELOAD_FLAG%

for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -match '^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)' -and $_.InterfaceAlias -notmatch 'Loopback|vEthernet|Virtual' } | Select-Object -First 1).IPAddress; if ($ip) { $ip }"`) do echo LAN URL: http://%%I:8000/

timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8000/"
echo.
echo ScanFlow Studio is running.
echo Usage: start_studio.bat [turbo^|quality^|q8] [--dev]
echo Close this window to stop the backend.
pause >nul
