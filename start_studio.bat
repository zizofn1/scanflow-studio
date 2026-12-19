@echo off
title ScanFlow Studio Launcher
cd /d "%~dp0"

set "PY=python"
if exist "ocr-env\Scripts\python.exe" set "PY=ocr-env\Scripts\python.exe"

REM Select GGUF model ("7b" -> 7B Q4_K_M, "q8" -> 1.8B Q8_0, default -> Turbo 1.8B Q4_K_M)
set "MODEL_PATH="
if /I "%~1"=="7b" (
    if exist "models\Hy-MT3-7B-MangaAR-Q4_K_M.gguf" set "MODEL_PATH=models\Hy-MT3-7B-MangaAR-Q4_K_M.gguf"
)
if /I "%~1"=="q8" (
    if exist "models\Hy-MT3-1.8B-MangaAR-Q8_0.gguf" set "MODEL_PATH=models\Hy-MT3-1.8B-MangaAR-Q8_0.gguf"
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
echo   ScanFlow Studio v3 — Turbo Local Pipeline
echo ==================================================
echo Using Python: %PY%

REM Check if llama-server is already running on 8080
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8080/health -TimeoutSec 1; exit 0 } catch { exit 1 }"
if %errorlevel% neq 0 (
    if not "%MODEL_PATH%"=="" (
        echo [LLM] Starting Turbo llama-server on Intel Graphics Vulkan ^(%MODEL_PATH%, 6 parallel slots^)...
        start "ScanFlow LLM Server" /MIN /BELOWNORMAL llama-server -m "%MODEL_PATH%" -ngl 99 -t 6 -fa on -ctk q8_0 -ctv q8_0 -c 3072 -np 6 -b 512 -ub 512 -cb --port 8080
    ) else (
        echo [WARN] No GGUF model found in models\ folder. Start llama-server manually on port 8080.
    )
) else (
    echo [OK] llama-server is already ONLINE on port 8080.
)

echo.
echo Starting ScanFlow Studio Backend (auto-reload ON) on http://127.0.0.1:8000/ ...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'scraper_bridge' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
start "ScanFlow Backend" /B "%PY%" scraper_bridge.py

timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8000/"
echo.
echo ScanFlow Studio is running.
echo Tip: Run "start_studio.bat 7b" to launch with Hy-MT3-7B-MangaAR instead of 1.8B.
echo Close this window to stop the backend.
pause >nul
