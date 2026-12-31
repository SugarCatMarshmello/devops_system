@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [CMDB] 正在启动云资源运维后台前后端一体化服务（127.0.0.1:8000）...
echo [CMDB] 服务将在运行 2 分钟（120 秒）后自动停止。
python -c "import threading, os, uvicorn; threading.Timer(120.0, lambda: (print('\n[CMDB] 2 分钟验证时间已到，服务已自动关闭。'), os._exit(0))).start(); uvicorn.run('app.main:app', host='127.0.0.1', port=8000)"
if errorlevel 1 (
    echo.
    echo [提示] 启动失败，请确认当前 Python 环境已安装项目依赖（pip install -r requirements.txt）。
    pause
)
