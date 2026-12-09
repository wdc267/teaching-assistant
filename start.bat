@echo off
REM 生产启动：前端已构建到 backend/app/static
setlocal
cd /d "%~dp0backend"

if not exist ".env" (
  echo [ERROR] 缺少 backend\.env，请先复制 .env.example 并填写 MODEL_API_KEY
  exit /b 1
)

python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
endlocal
