@echo off
chcp 936 >nul
REM ============================================================
REM  VidHub scraper - portable launcher
REM
REM  First time: run "一键安装.bat" (or: python setup.py)
REM ============================================================
title VidHub Scraper
cd /d "%~dp0"

REM --- locate python: local folder first, then system ---
set PY=
if exist "%~dp0python\pythonw.exe" set PY=%~dp0python\pythonw.exe
if not "%PY%"=="" goto :launch

py -3 -c "import sys,tkinter" >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0vidhub_gui.py"
    goto :end
)

for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\pythonw.exe"
    "C:\Python313\pythonw.exe"
    "C:\Python312\pythonw.exe"
) do (
    if exist %%P (
        set PY=%%~P
        goto :launch
    )
)

echo.
echo   [ERROR] No GUI-capable Python found (needs tkinter).
echo.
echo   Please run "一键安装.bat" first, or install Python from
echo   https://www.python.org/downloads/ (tick "tcl/tk and IDLE").
echo.
pause
goto :end

:launch
start "" "%PY%" "%~dp0vidhub_gui.py"
goto :end

:end
