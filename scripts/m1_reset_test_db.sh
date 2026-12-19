#!/usr/bin/env bash
# M1: recreate semantic_memory_test from empty + alembic upgrade head.
# Never targets production. Requires local Compose Postgres.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${ATLAS_SYNAPSE_LOCAL_PG_CONTAINER:-atlas-synapse-postgres-1}"
TEST_DB="${ATLAS_SYNAPSE_TEST_DB:-semantic_memory_test}"

case "$TEST_DB" in
  atlas_synapse|atlas_synapse_backup_inspect)
    echo "Refusing production-reserved name: $TEST_DB" >&2
    exit 1
    ;;
esac

docker exec "$CONTAINER" psql -U semantic_memory -d postgres -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='${TEST_DB}' AND pid <> pg_backend_pid();" \
  >/dev/null || true
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -c "DROP DATABASE IF EXISTS ${TEST_DB};"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -c "CREATE DATABASE ${TEST_DB} OWNER semantic_memory;"

cd "$ROOT"
# shellcheck disable=SC1091
. .venv/bin/activate
export ATLAS_SYNAPSE_TEST_MODE=1
export DATABASE_URL="postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/${TEST_DB}"
alembic upgrade head
docker exec "$CONTAINER" psql -U semantic_memory -d "$TEST_DB" -c \
  "SELECT version_num FROM alembic_version; SELECT count(*) AS entities FROM entity;"
echo "Clean test DB ready: ${TEST_DB}"
