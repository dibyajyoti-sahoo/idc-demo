#!/bin/bash
# IDC-POC — start the full stack (database → agent → ui → monitoring)
#
# Usage: ./start.sh [flags]
#
#   --build          rebuild images first (after requirements/UI changes)
#   --no-langfuse    skip the monitoring stack AND turn tracing off in the agent
#   --no-seed        don't load demo data
#   --no-embed       don't generate embeddings
#   --help           this message
#
# Env overrides:
#   ADMIN_USERNAME / ADMIN_PASSWORD / ADMIN_EMAIL   super admin (default admin/admin)

ROOT="$(cd "$(dirname "$0")" && pwd)"
BUILD=""
LANGFUSE=1
FAILED=0

# Flags in any order. Single-dash spellings are accepted too — "-no-langfuse" is
# what fingers type, and refusing it teaches nobody anything.
for arg in "$@"; do
  case "$arg" in
    --build|-build)             BUILD="--build" ;;
    --no-langfuse|-no-langfuse) LANGFUSE=0 ;;
    --no-seed|-no-seed)         SKIP_SEED=1 ;;
    --no-embed|-no-embed)       SKIP_EMBED=1 ;;
    --help|-h)                  sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)  echo "❌ unknown flag: $arg"; echo "   try: ./start.sh --help"; exit 1 ;;
  esac
done

# Tell the AGENT, not just docker. Without this the agent still builds a Langfuse
# callback on every LLM call and waits on a host that is not there — the request
# succeeds, but it pays for the timeout first.
if [ "$LANGFUSE" = "0" ]; then
  export LANGFUSE_ENABLED=false
  echo "▶ Langfuse disabled — monitoring stack skipped, tracing off in the agent"
else
  export LANGFUSE_ENABLED=true
fi

ADMIN_USERNAME="${ADMIN_USERNAME:-admin}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-admin}"
ADMIN_EMAIL="${ADMIN_EMAIL:-admin@idc.in}"
PGUSER_="${POSTGRES_USER:-idc}"
PGDB_="${POSTGRES_DB:-idc_poc}"

# docker running?
if ! docker info >/dev/null 2>&1; then
  echo "❌ Docker is not running. Start Docker and try again."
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

# ============================================================================
#  Database setup — every step is idempotent, safe to run on each start
# ============================================================================
echo ""
echo "▶ waiting for the API to reach Postgres..."
for i in $(seq 1 30); do
  docker exec idc_poc_api python -c "from app.db import engine; engine.connect().close()" \
    >/dev/null 2>&1 && break
  sleep 2
done

echo ""
echo "▶ [1/7] migrations"
docker exec idc_poc_api python -m seed.migrate_v2 || FAILED=1

echo ""
echo "▶ [2/7] roles (9 predefined RBAC roles)"
docker exec idc_poc_api python -c "
from app.db import SessionLocal
from app import permissions as P
db = SessionLocal(); print('  roles available:', P.seed_roles(db)); db.close()" || FAILED=1

echo ""
echo "▶ [3/7] demo data"
EMPLOYEES=$(docker exec idc_poc_db psql -U "$PGUSER_" -d "$PGDB_" \
            -tAc "SELECT count(*) FROM employee" 2>/dev/null | tr -d '[:space:]')
if [ "${SKIP_SEED:-0}" = "1" ]; then
  echo "  skipped (--no-seed)"
elif [ "${EMPLOYEES:-0}" -gt 0 ] 2>/dev/null; then
  echo "  already present ($EMPLOYEES employees) — skipped"
else
  docker exec idc_poc_api python -m seed.seed_data || FAILED=1
fi

echo ""
echo "▶ [4/7] designation catalog + backfill"
docker exec idc_poc_api python -m seed.designations_sync || FAILED=1

# Verify rather than assume. The sync is an upsert against a catalog that lives in
# database/app/designations.py — if the container is running an image built before
# that file existed, the script "succeeds" and writes nothing, which is exactly the
# kind of silent no-op that costs an afternoon.
WANT=$(docker exec idc_poc_api python -c \
       "from app.designations import DESIGNATIONS; print(len(DESIGNATIONS))" 2>/dev/null \
       | tr -d '[:space:]')
HAVE=$(docker exec idc_poc_db psql -U "$PGUSER_" -d "$PGDB_" \
       -tAc "SELECT count(*) FROM designation" 2>/dev/null | tr -d '[:space:]')
if [ -z "$WANT" ]; then
  echo "  ❌ this image has no designation catalog — it was built before"
  echo "     database/app/designations.py existed. Rebuild:  ./start.sh --build"
  FAILED=1
elif [ "${HAVE:-0}" -lt "${WANT:-0}" ] 2>/dev/null; then
  echo "  ⚠️  only ${HAVE:-0} of $WANT designations are in the database"
  FAILED=1
else
  echo "  ✅ $HAVE designations in the catalog"
fi

echo ""
echo "▶ [5/7] clients + project managers with real capacity"
docker exec idc_poc_api python -m seed.master_data || FAILED=1

echo ""
echo "▶ [6/7] super admin"
docker exec idc_poc_api python -c "
from sqlalchemy import text
from app.db import SessionLocal
from app.auth import hash_password
u, p, e = '${ADMIN_USERNAME}', '${ADMIN_PASSWORD}', '${ADMIN_EMAIL}'
db = SessionLocal()
rid = db.execute(text(\"SELECT role_id FROM role WHERE name='Super Admin'\")).scalar()
uid = db.execute(text('SELECT user_id FROM app_user WHERE lower(username)=lower(:u)'), {'u': u}).scalar()
if uid:
    db.execute(text(\"UPDATE app_user SET role='Super Admin', role_id=:r, active=TRUE WHERE user_id=:i\"),
               {'r': rid, 'i': uid})
    print(f'  {u} already exists — Super Admin role confirmed')
else:
    db.execute(text('''INSERT INTO app_user (username, email, full_name, password_hash, role,
                                             role_id, must_change_password)
                       VALUES (:u,:e,'Administrator',:p,'Super Admin',:r,FALSE)'''),
               {'u': u, 'e': e, 'p': hash_password(p), 'r': rid})
    print(f'  created {u} / {p}  ({e})')
db.commit(); db.close()" || FAILED=1

echo ""
echo "▶ [7/7] embeddings (AI estimates + knowledge search)"
PENDING=$(docker exec idc_poc_db psql -U "$PGUSER_" -d "$PGDB_" \
          -tAc "SELECT count(*) FROM task WHERE embedding IS NULL AND delete_status=FALSE" 2>/dev/null | tr -d '[:space:]')
if [ "${SKIP_EMBED:-0}" = "1" ]; then
  echo "  skipped (--no-embed)"
elif [ "${PENDING:-0}" -eq 0 ] 2>/dev/null; then
  echo "  already generated — skipped"
else
  echo "  embedding $PENDING task(s) — this can take a minute..."
  if docker exec idc_poc_api python -m seed.embed_data; then
    echo "  ✅ embeddings ready"
  else
    echo "  ⚠️  needs OPENAI_API_KEY in database/.env — run later:"
    echo "     docker exec idc_poc_api python -m seed.embed_data"
  fi
fi

echo ""
echo "▶ data summary"
docker exec idc_poc_api python -m seed.summary 2>/dev/null | head -20

start_service "agent" agent
start_service "ui"    ui

if [ "$LANGFUSE" = "1" ]; then
  start_service "monitoring (langfuse)" monitoring
else
  echo ""
  echo "▶ monitoring (langfuse) — skipped (--no-langfuse)"
fi

echo ""
echo "──────────────── containers ────────────────"
docker ps --format "table {{.Names}}\t{{.Status}}" | grep -E "NAMES|idc|langfuse"

# Only check what we actually asked for — reporting langfuse as "NOT running"
# when you told it not to run is noise, not a warning.
EXPECTED="idc_poc_db idc_poc_api idc_poc_agent idc_poc_ui"
[ "$LANGFUSE" = "1" ] && EXPECTED="$EXPECTED langfuse_db idc_langfuse"

echo ""
for c in $EXPECTED; do
  if [ -z "$(docker ps -q -f name=^${c}$)" ]; then
    echo "  ❌ $c is NOT running   → docker logs $c --tail 30"
    FAILED=1
  fi
done

echo ""
if [ "$FAILED" = "0" ]; then
  echo "✅ All services up:"
else
  echo "⚠️  Some steps failed (see above). URLs for what is running:"
fi
echo "   UI        → http://localhost:3000            (public via tunnel)"
[ "$LANGFUSE" = "1" ] && \
echo "   Langfuse  → http://localhost:3001            (public via tunnel)"
echo "   API docs  → http://localhost:18000/docs      (loopback only)"
echo "   Agent     → http://localhost:18001/docs      (loopback only)"
echo "   Postgres  → psql -h 127.0.0.1 -p 15432 -U ${PGUSER_} ${PGDB_}"
echo ""
echo "🔑 App login:       ${ADMIN_USERNAME} / ${ADMIN_PASSWORD}   (Super Admin)"
if [ "$LANGFUSE" = "1" ]; then
  echo "🔑 Langfuse login:  admin@idcpoc.com / idc-poc-admin"
  echo "   Change these passwords after first login."
else
  echo "   Change this password after first login."
  echo ""
  echo "ℹ️  Tracing is off for this run only. Starting the agent by hand later"
  echo "   (docker compose up -d in agent/) turns it back on — re-run"
  echo "   ./start.sh --no-langfuse, or export LANGFUSE_ENABLED=false first."
fi
