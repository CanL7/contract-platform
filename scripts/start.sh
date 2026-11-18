#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker not found. Install Docker Desktop / Docker Engine." >&2
  exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
  echo "Docker Compose is not available. Start Docker first." >&2
  exit 1
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo ".env created. Fill DEEPSEEK_API_KEY if needed; leave empty for local Ollama."
fi

port="$(sed -n 's/^[[:space:]]*PORT[[:space:]]*=[[:space:]]*//p' .env | tail -n 1)"
port="${port%%#*}"
port="$(printf '%s' "$port" | tr -d '\r' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
port="${port//\"/}"
port="${port//\'/}"
port="${port:-8100}"
case "$port" in
  ''|*[!0-9]*) echo "Invalid PORT in .env: $port" >&2; exit 1 ;;
esac
if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
  echo "PORT out of range (1-65535): $port" >&2
  exit 1
fi

mkdir -p data
if [ "$(uname -s)" = "Linux" ] && [ -d data ]; then
  owner="$(stat -c '%u' data)"
  if [ "$owner" != "1000" ]; then
    echo "data/ is owned by UID $owner but container uses UID 1000." >&2
    echo "Run: sudo chown -R 1000:1000 data" >&2
    exit 1
  fi
fi

docker compose up -d --build

cid="$(docker compose ps -q app)"
if [ -z "$cid" ]; then
  echo "App container not found after compose up." >&2
  exit 1
fi
cid="$(printf '%s\n' "$cid" | head -n 1)"

echo "Waiting for container health check..."
for i in $(seq 1 60); do
  status="$(docker inspect --format '{{.State.Health.Status}}' "$cid" 2>/dev/null || true)"
  if [ "$status" = "healthy" ]; then
    echo "Service is up: http://localhost:$port"
    exit 0
  fi
  sleep 1
done

echo "Service not healthy within 60s. Run: docker compose logs app" >&2
exit 1
