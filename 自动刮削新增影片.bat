@echo off
chcp 936 >nul
title 115 新增影片自动刮削
cd /d "%~dp0"

REM 优先用便携包自带的 Python，找不到就用系统 Python
set "PY="
if exist "%~dp0python\python.exe" set "PY=%~dp0python\python.exe"
if not defined PY (
  for %%P in (python.exe py.exe) do (
    if not defined PY (
      %%P -c "import sys" >nul 2>&1 && set "PY=%%~$PATH:P"
    )
  )
)
if not defined PY (
  echo.
  echo   [错误] 找不到 Python，请先运行 一键安装.bat
  echo.
  pause
  exit /b 1
)

"%PY%" "%~dp0vidhub_newscan.py" -i %*
echo.
pause
