@echo off
title Job Application Agent
echo ==========================================
echo   Job Application Agent - Local Server
echo ==========================================
echo.

cd /d "%~dp0"

rem Change this to the name of your own Cloudflare Tunnel.
set TUNNEL_NAME=job-agent-api

echo [1/2] Starting Cloudflare Tunnel...
start "Cloudflare Tunnel" cmd /c "cloudflared tunnel run %TUNNEL_NAME%"
timeout /t 2 /nobreak >nul

echo [2/2] Starting FastAPI backend on http://127.0.0.1:8000 ...
echo.
echo   Health:    http://127.0.0.1:8000/health
echo.
echo   Close this window to stop the server.
echo ==========================================
echo.
.venv\Scripts\python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
