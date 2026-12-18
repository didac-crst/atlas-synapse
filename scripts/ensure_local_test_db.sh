#!/usr/bin/env bash
# Ensure local Compose scrap Postgres has an isolated semantic_memory_test DB/role.
# Does NOT touch satellite-postgres-timescale / atlas_synapse.
set -euo pipefail

CONTAINER="${ATLAS_SYNAPSE_LOCAL_PG_CONTAINER:-atlas-synapse-postgres-1}"
PSQL=(docker exec -i "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1)

"${PSQL[@]}" <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'semantic_memory_test') THEN
    CREATE ROLE semantic_memory_test LOGIN PASSWORD 'semantic_memory_test';
  END IF;
END$$;
SQL

if ! docker exec "$CONTAINER" psql -U semantic_memory -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname='semantic_memory_test'" | grep -q 1; then
  docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE semantic_memory_test OWNER semantic_memory_test;"
fi

"${PSQL[@]}" <<'SQL'
ALTER DATABASE semantic_memory_test OWNER TO semantic_memory_test;
REVOKE ALL ON DATABASE semantic_memory FROM PUBLIC;
REVOKE ALL ON DATABASE semantic_memory FROM semantic_memory_test;
GRANT CONNECT, TEMPORARY ON DATABASE semantic_memory_test TO semantic_memory_test;
GRANT CONNECT, TEMPORARY ON DATABASE semantic_memory_test TO semantic_memory;
SQL

echo "OK: semantic_memory_test role/db isolated on ${CONTAINER}"
