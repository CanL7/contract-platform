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

clean_env_value() {
  local value="$1"
  value="$(printf '%s' "$value" | tr -d '\r' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  if [ -z "$value" ]; then
    printf ''
    return
  fi
  local first="${value:0:1}"
  if [ "$first" = "'" ] || [ "$first" = '"' ]; then
    local rest="${value:1}"
    local closing
    if [ "$first" = "'" ]; then
      closing="${rest%%\'*}"
    else
      closing="${rest%%\"*}"
    fi
    if [ "$closing" = "$rest" ]; then
      printf '%s' "$value"
    else
      printf '%s' "$closing"
    fi
    return
  fi
  case "$value" in
    \#*) printf ''; return ;;
  esac
  printf '%s' "$value" | sed -E 's/[[:space:]]+#.*$//'
}

port="$(sed -n 's/^[[:space:]]*PORT[[:space:]]*=[[:space:]]*//p' .env | tail -n 1)"
port="$(clean_env_value "$port")"
port="${port:-8100}"
case "$port" in
  ''|*[!0-9]*) echo "Invalid PORT in .env: $port" >&2; exit 1 ;;
esac
if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
  echo "PORT out of range (1-65535): $port" >&2
  exit 1
fi

mkdir -p data
if [ "$(uname -s)" = "Linux" ]; then
  owner="$(stat -c '%u:%g' data 2>/dev/null || echo unknown)"
  if [ ! -w data ]; then
    echo "data/ owner=$owner is not writable by the current user; the container needs write access." >&2
    echo "Run: sudo chown -R \$(id -u):\$(id -g) data && chmod u+rwx data" >&2
    exit 1
  fi
  if [ "$owner" != "1000:1000" ]; then
    echo "Warning: data/ owner=$owner (container runs as UID/GID 1000:1000); writes may fail." >&2
    echo "If the app cannot write data/, run: sudo chown -R 1000:1000 data" >&2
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
