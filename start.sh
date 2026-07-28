#!/bin/bash
# IDC-POC — start the full stack (database → agent → ui → monitoring)
# Usage: ./start.sh            normal start
#        ./start.sh --build    rebuild images first (after requirements/UI changes)

ROOT="$(cd "$(dirname "$0")" && pwd)"
BUILD=""
[ "$1" = "--build" ] && BUILD="--build"
FAILED=0

# docker running?
if ! docker info >/dev/null 2>&1; then
  echo "❌ Docker is not running. Start Docker Desktop and try again."
  exit 1
fi

# The database compose file owns the idc_net network — it is created there.
# If a stray network exists that compose did not create, drop it so compose can own it.
if docker network inspect idc_net >/dev/null 2>&1; then
  if [ -z "$(docker network inspect idc_net -f '{{index .Labels "com.docker.compose.network"}}')" ]; then
    echo "▶ removing stray idc_net network (not created by compose)..."
    docker network rm idc_net >/dev/null 2>&1 || \
      echo "  ⚠️  could not remove idc_net — run ./stop.sh first, then retry"
  fi
fi

start_service () {
  local name="$1" dir="$2"
  echo ""
  echo "▶ starting $name..."
  if [ ! -f "$ROOT/$dir/docker-compose.yml" ]; then
    echo "  ⚠️  skipped — $dir/docker-compose.yml not found"
    return
  fi
  if (cd "$ROOT/$dir" && docker compose up -d --remove-orphans $BUILD); then
    echo "  ✅ $name up"
  else
    echo "  ❌ $name FAILED (see error above)"
    FAILED=1
  fi
}

start_service "database (postgres + api)" database
start_service "agent"                     agent
start_service "ui"                        ui
start_service "monitoring (langfuse)"     monitoring

echo ""
echo "──────────────── containers ────────────────"
docker ps --format "table {{.Names}}\t{{.Status}}" | grep -E "NAMES|idc|langfuse"

echo ""
for c in idc_poc_db idc_poc_api idc_poc_agent idc_poc_ui langfuse_db idc_langfuse; do
  if [ -z "$(docker ps -q -f name=^${c}$)" ]; then
    echo "  ❌ $c is NOT running   → docker logs $c --tail 30"
    FAILED=1
  fi
done

echo ""
if [ "$FAILED" = "0" ]; then
  echo "✅ All services up:"
else
  echo "⚠️  Some services did not start (see above). URLs for what is running:"
fi
echo "   UI        → http://localhost:3000            (public via tunnel)"
echo "   Langfuse  → http://localhost:3001            (public via tunnel)"
echo "   API docs  → http://localhost:18000/docs      (loopback only)"
echo "   Agent     → http://localhost:18001/docs      (loopback only)"
echo "   Postgres  → psql -h 127.0.0.1 -p 15432 -U idc idc_poc"
