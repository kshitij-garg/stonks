@echo off
title QuantRebalance - Institutional Portfolio Rebalancer
color 0B
setlocal enabledelayedexpansion

echo.
echo  =============================================================
echo    QuantRebalance - Institutional Portfolio Engine
echo  =============================================================
echo.

:: Detect Python
echo [1/3] Detecting Python environment...
for %%P in ("py -3.13" "py -3" "python" "py -3.14") do (
    %%~P -c "import flask" >nul 2>&1
    if !errorlevel! equ 0 (
        set PYTHON_CMD=%%~P
        goto :PYTHON_FOUND
    )
)

:: If flask is not found in any installed Python, find the first available Python and install requirements
for %%P in ("py -3.13" "py -3" "python" "py -3.14") do (
    %%~P --version >nul 2>&1
    if !errorlevel! equ 0 (
        set PYTHON_CMD=%%~P
        echo       Installing dependencies using !PYTHON_CMD!...
        !PYTHON_CMD! -m pip install -r requirements.txt
        goto :PYTHON_FOUND
    )
)

color 0C
echo [ERROR] Python not found! Please install Python 3.8+ from https://www.python.org/
pause
exit /b 1

:PYTHON_FOUND
echo       Found Python: !PYTHON_CMD!

:: Check if port 5000 is already running
netstat -an | findstr ":5000.*LISTENING" >nul 2>&1
if %errorlevel% equ 0 (
    echo [2/3] Server already running on port 5000.
) else (
    echo [2/3] Starting QuantRebalance Backend on http://127.0.0.1:5000...
    start "QuantRebalance Server" cmd /k "!PYTHON_CMD! app.py"
    timeout /t 3 /nobreak >nul
)

:: Open Browser
echo [3/3] Opening QuantRebalance Terminal in your browser...
start http://127.0.0.1:5000

echo.
color 0A
echo  =============================================================
echo    QuantRebalance is live!
echo    URL: http://127.0.0.1:5000
echo  =============================================================
echo.
timeout /t 3 /nobreak >nul
exit
