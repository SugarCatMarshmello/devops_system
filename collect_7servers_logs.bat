@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run_venv
python -m app.scripts.collect_server_logs %*
goto done

:run_venv
".venv\Scripts\python.exe" -m app.scripts.collect_server_logs %*

:done
echo.
pause
