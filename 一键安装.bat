@echo off
chcp 936 >nul
REM ============================================================
REM  One-click setup - portable edition
REM  Detects Python / installs Pillow / writes config / registers
REM  the MetaTube service for auto-start.
REM ============================================================
title VidHub Scraper - Setup
cd /d "%~dp0"

set PY=
if exist "%~dp0python\python.exe" set PY=%~dp0python\python.exe
if not "%PY%"=="" goto :run

py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0setup.py"
    goto :after
)

for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
) do (
    if exist %%P (
        set PY=%%~P
        goto :run
    )
)

echo.
echo   [ERROR] No Python found on this PC.
echo.
echo   Please install Python 3.10+ from https://www.python.org/downloads/
echo   and tick "tcl/tk and IDLE" + "Add Python to PATH".
echo.
pause
exit /b 1

:run
"%PY%" "%~dp0setup.py"

:after
echo.
pause
