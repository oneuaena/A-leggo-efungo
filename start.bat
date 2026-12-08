@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo 需要 64 位 Python 3.10、3.11 或 3.12（x86_64）。
  exit /b 1
)
python -c "import platform,sys; raise SystemExit(0 if sys.version_info.major == 3 and 10 ^<= sys.version_info.minor ^< 13 and platform.machine().lower() == 'amd64' else 1)" >nul 2>nul
if errorlevel 1 (
  echo 需要 64 位 Python 3.10、3.11 或 3.12（x86_64）。
  exit /b 1
)
where node >nul 2>nul
if errorlevel 1 (
  echo 需要安装 Node.js 20.9 或更高版本及 npm。
  exit /b 1
)
where npm >nul 2>nul
if errorlevel 1 (
  echo 需要安装 Node.js 20.9 或更高版本及 npm。
  exit /b 1
)
node -e "const [major, minor] = process.versions.node.split('.').map(Number); process.exit(major ^> 20 ^|^| (major === 20 ^&^& minor ^>= 9) ? 0 : 1)" >nul 2>nul
if errorlevel 1 (
  echo 需要 Node.js 20.9 或更高版本。
  exit /b 1
)
if not exist .env copy .env.example .env
for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
  if not "%%A"=="" set "%%A=%%B"
)
if not defined HOST set HOST=127.0.0.1
if /I not "%HOST%"=="127.0.0.1" if /I not "%HOST%"=="localhost" (
  echo 安全限制：当前版本没有登录和案卷隔离，只能绑定 127.0.0.1 或 localhost。
  exit /b 1
)
if not defined BACKEND_PORT set BACKEND_PORT=8000
if not defined FRONTEND_PORT set FRONTEND_PORT=3000
python -m venv backend\.venv
call backend\.venv\Scripts\activate
pip install -r backend\requirements.txt
if errorlevel 1 (
  echo 后端依赖安装失败。中文 OCR 支持 Windows x64 的 Python 3.10–3.12，请检查网络和平台兼容性后重试。
  exit /b 1
)
python -c "import numpy, PIL, pypdfium2, rapidocr_onnxruntime" >nul 2>nul
if errorlevel 1 (
  echo 本机中文 OCR 依赖安装或加载失败。请检查网络、Windows x64 Python 3.10–3.12 和平台兼容性后重试。
  exit /b 1
)
if not exist frontend\node_modules (
  pushd frontend
  call npm ci
  if errorlevel 1 (
    popd
    exit /b 1
  )
  popd
)
echo 后端  http://%HOST%:%BACKEND_PORT%
echo 前端  http://%HOST%:%FRONTEND_PORT%
echo 打开前端后点击「加载演示案卷」。看到待办后再点「提交演示补充包」。
start "efango-backend" cmd /c "cd /d %~dp0backend && call ..\backend\.venv\Scripts\activate && uvicorn app.main:app --host %HOST% --port %BACKEND_PORT%"
start "efango-frontend" cmd /c "cd /d %~dp0frontend && set NEXT_PUBLIC_API_BASE=http://%HOST%:%BACKEND_PORT% && npm run dev -- --hostname %HOST% --port %FRONTEND_PORT%"
endlocal
