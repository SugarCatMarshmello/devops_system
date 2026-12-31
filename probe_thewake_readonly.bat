@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m app.scripts.tencent_cli probe-and-init
) else (
    python -m app.scripts.tencent_cli probe-and-init
)

echo.
pause
