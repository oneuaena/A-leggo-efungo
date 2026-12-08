#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
if ! command -v python3 >/dev/null 2>&1; then
  echo "需要 64 位 Python 3.10、3.11 或 3.12（x86_64）。"
  exit 1
fi
python3 -c 'import platform, sys; system=platform.system(); machine=platform.machine().lower(); mac_version=tuple(int(part) for part in platform.mac_ver()[0].split(".")[:2] if part.isdigit()); supported=(system == "Linux" and machine in ("x86_64", "aarch64", "arm64")) or (system == "Darwin" and machine in ("x86_64", "arm64") and mac_version >= (13, 0)); raise SystemExit(0 if (3, 10) <= sys.version_info[:2] < (3, 13) and supported else 1)' || {
  echo "需要 64 位 Python 3.10–3.12：Linux x86_64/aarch64（glibc 2.27+）或 macOS 13+（Intel/Apple Silicon）。"
  exit 1
}
if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  echo "需要安装 Node.js 20.9 或更高版本及 npm。"
  exit 1
fi
node -e 'const [major, minor] = process.versions.node.split(".").map(Number); process.exit(major > 20 || (major === 20 && minor >= 9) ? 0 : 1)' || {
  echo "需要 Node.js 20.9 或更高版本。"
  exit 1
}
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "已复制 .env.example 为 .env。请填写 LLM_API_KEY 后再启动，否则顶栏会提示未配置 API。"
fi
set -a
# shellcheck disable=SC1091
source .env
set +a
python3 -m venv backend/.venv
# shellcheck disable=SC1091
source backend/.venv/bin/activate
if ! pip install -r backend/requirements.txt; then
  echo "后端依赖安装失败。中文 OCR 支持 Python 3.10–3.12：Linux x86_64/aarch64（glibc 2.27+）或 macOS 13+。请检查网络和平台兼容性后重试。"
  exit 1
fi
python3 -c 'import numpy, PIL, pypdfium2, rapidocr_onnxruntime' || {
  echo "本机中文 OCR 依赖安装或加载失败。请检查网络、Python 3.10–3.12 和支持的平台后重试。"
  exit 1
}
if [[ ! -x backend/.venv/bin/uvicorn ]]; then
  echo "后端依赖安装失败。"
  exit 1
fi
if [[ ! -d frontend/node_modules ]]; then
  (cd frontend && npm ci)
fi
HOST="${HOST:-127.0.0.1}"
if [[ "$HOST" != "127.0.0.1" && "$HOST" != "localhost" ]]; then
  echo "安全限制：当前版本没有登录和案卷隔离，只能绑定 127.0.0.1 或 localhost。"
  exit 1
fi
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"
(
  cd backend
  exec uvicorn app.main:app --host "$HOST" --port "$BACKEND_PORT"
) &
BACK_PID=$!
(
  cd frontend
  export NEXT_PUBLIC_API_BASE="http://${HOST}:${BACKEND_PORT}"
  exec npm run dev -- --hostname "$HOST" --port "$FRONTEND_PORT"
) &
FRONT_PID=$!
trap 'kill $BACK_PID $FRONT_PID 2>/dev/null || true' EXIT
echo "后端  http://${HOST}:${BACKEND_PORT}"
echo "前端  http://${HOST}:${FRONTEND_PORT}"
echo "打开前端后点击「加载演示案卷」。看到待办后再点「提交演示补充包」。"
wait
