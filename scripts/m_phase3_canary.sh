#!/usr/bin/env bash
# Phase 3 isolated MCP canaries. Never touches production API/MCP/tunnel/DB.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/docker-compose.mcp-canary.yml")
LOCAL_PG="${ATLAS_SYNAPSE_LOCAL_PG_CONTAINER:-atlas-synapse-postgres-1}"
SOURCE_DB="${ATLAS_SYNAPSE_CANARY_SOURCE_DB:-atlas_synapse_m3_cutover_clone}"
COMPAT_DB="atlas_synapse_p3_compat_clone"
CLEAN_DB="atlas_synapse_p3_cleanbreak_clone"
CANARY_ROLE="atlas_p3_canary"
CANARY_PASSWORD="p3-canary-local-only"

refuse_prod() {
  case "$1" in
    atlas_synapse|atlas_synapse_backup_inspect|semantic_memory)
      echo "Refusing database name: $1" >&2
      exit 1
      ;;
  esac
}

refuse_prod "$SOURCE_DB"
refuse_prod "$COMPAT_DB"
refuse_prod "$CLEAN_DB"

echo "==> [phase3] Snapshot production container identity (must remain unchanged)"
PROD_API_STARTED="$(docker inspect atlas-synapse-api --format '{{.State.StartedAt}}' 2>/dev/null || true)"
PROD_API_IMAGE="$(docker inspect atlas-synapse-api --format '{{.Image}}' 2>/dev/null || true)"
PROD_MCP_NAME="$(docker ps --format '{{.Names}}' | grep -E 'atlas-synapse-mcp-run|atlas-synapse-mcp-1' | head -1 || true)"
PROD_MCP_STARTED=""
if [[ -n "${PROD_MCP_NAME}" ]]; then
  PROD_MCP_STARTED="$(docker inspect "$PROD_MCP_NAME" --format '{{.State.StartedAt}}')"
fi

echo "==> [phase3] Ensure source clone exists on $LOCAL_PG"
if ! docker exec "$LOCAL_PG" psql -U semantic_memory -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname='${SOURCE_DB}'" | grep -q 1; then
  echo "Source clone ${SOURCE_DB} missing." >&2
  exit 1
fi

echo "==> [phase3] Create isolated canary role (clone DBs only)"
docker exec -i "$LOCAL_PG" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${CANARY_ROLE}') THEN
    CREATE ROLE ${CANARY_ROLE} LOGIN PASSWORD '${CANARY_PASSWORD}';
  ELSE
    ALTER ROLE ${CANARY_ROLE} LOGIN PASSWORD '${CANARY_PASSWORD}';
  END IF;
END
\$\$;
REVOKE ALL ON DATABASE semantic_memory FROM ${CANARY_ROLE};
REVOKE ALL ON DATABASE semantic_memory_test FROM ${CANARY_ROLE};
SQL

recreate_clone() {
  local db="$1"
  echo "==> [phase3] Recreate isolated clone ${db} from ${SOURCE_DB}"
  docker exec -i "$LOCAL_PG" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 <<SQL
SELECT pg_terminate_backend(pid)
  FROM pg_stat_activity
 WHERE datname IN ('${SOURCE_DB}', '${db}')
   AND pid <> pg_backend_pid();
DROP DATABASE IF EXISTS ${db};
CREATE DATABASE ${db} TEMPLATE ${SOURCE_DB} OWNER ${CANARY_ROLE};
GRANT CONNECT ON DATABASE ${db} TO ${CANARY_ROLE};
SQL
  docker exec -i "$LOCAL_PG" psql -U semantic_memory -d "$db" -v ON_ERROR_STOP=1 <<SQL
GRANT ALL ON SCHEMA public TO ${CANARY_ROLE};
GRANT ALL ON ALL TABLES IN SCHEMA public TO ${CANARY_ROLE};
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO ${CANARY_ROLE};
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO ${CANARY_ROLE};
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO ${CANARY_ROLE};
SQL
}

recreate_clone "$COMPAT_DB"
recreate_clone "$CLEAN_DB"

if [[ "${PHASE3_SKIP_BUILD:-}" != "1" ]]; then
  echo "==> [phase3] Build workspace image satellite-atlas-synapse:canary"
  "${COMPOSE[@]}" build mcp-canary
else
  echo "==> [phase3] Skip image rebuild (PHASE3_SKIP_BUILD=1)"
fi

echo "==> [phase3] Migrate isolated clones"
"${COMPOSE[@]}" run --rm migrate-canary
"${COMPOSE[@]}" run --rm migrate-cleanbreak

echo "==> [phase3] Start isolated HTTP canaries on 127.0.0.1:5061/5062"
"${COMPOSE[@]}" --profile http-canary --profile http-cleanbreak up -d api-canary api-cleanbreak
for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:5061/health/live >/dev/null 2>&1 && curl -fsS http://127.0.0.1:5062/health/live >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
curl -fsS http://127.0.0.1:5061/health/live >/dev/null
curl -fsS http://127.0.0.1:5062/health/live >/dev/null

echo "==> [phase3] Run MCP/HTTP canary scenarios"
set +e
PYTHONPATH="$ROOT/src:$ROOT/scripts" "$ROOT/.venv/bin/python" "$ROOT/scripts/m_phase3_canary.py" all
STATUS=$?
set -e

echo "==> [phase3] Stop isolated HTTP canaries"
"${COMPOSE[@]}" --profile http-canary --profile http-cleanbreak stop api-canary api-cleanbreak || true
"${COMPOSE[@]}" --profile http-canary --profile http-cleanbreak rm -f api-canary api-cleanbreak || true

echo "==> [phase3] Verify production containers were not restarted"
AFTER_API_STARTED="$(docker inspect atlas-synapse-api --format '{{.State.StartedAt}}' 2>/dev/null || true)"
AFTER_API_IMAGE="$(docker inspect atlas-synapse-api --format '{{.Image}}' 2>/dev/null || true)"
if [[ -n "$PROD_API_STARTED" && "$AFTER_API_STARTED" != "$PROD_API_STARTED" ]]; then
  echo "Production API StartedAt changed: $PROD_API_STARTED -> $AFTER_API_STARTED" >&2
  exit 1
fi
if [[ -n "$PROD_API_IMAGE" && "$AFTER_API_IMAGE" != "$PROD_API_IMAGE" ]]; then
  echo "Production API image changed" >&2
  exit 1
fi
if [[ -n "$PROD_MCP_NAME" ]]; then
  AFTER_MCP_STARTED="$(docker inspect "$PROD_MCP_NAME" --format '{{.State.StartedAt}}')"
  if [[ "$AFTER_MCP_STARTED" != "$PROD_MCP_STARTED" ]]; then
    echo "Production MCP StartedAt changed" >&2
    exit 1
  fi
fi

echo "[phase3] Production MCP/API/tunnel unchanged."
exit "$STATUS"
