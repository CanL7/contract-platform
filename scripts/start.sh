#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "未找到 docker，请先安装 Docker Desktop / Docker Engine。" >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose 不可用，请确认 Docker 已启动。" >&2
  exit 1
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "已生成 .env，请按需填写 DEEPSEEK_API_KEY；留空则使用本地 Ollama。"
fi

docker compose up -d --build

echo "等待服务健康检查..."
for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8100/api/health >/dev/null 2>&1; then
    echo "服务已启动：http://localhost:8100"
    exit 0
  fi
  sleep 1
done

echo "服务 60 秒内未就绪，请运行 docker compose logs app 查看。" >&2
exit 1
