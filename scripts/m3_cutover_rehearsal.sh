#!/usr/bin/env bash
# Milestone M3 — production cutover rehearsal on an isolated clone.
# NEVER targets production atlas_synapse / timescale write paths.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${ATLAS_SYNAPSE_LOCAL_PG_CONTAINER:-atlas-synapse-postgres-1}"
CLONE_DB="${ATLAS_SYNAPSE_M3_CLONE_DB:-atlas_synapse_m3_cutover_clone}"
DUMP="${ATLAS_SYNAPSE_PCA_DUMP:-/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z/atlas_synapse-20261218T192431Z.dump}"
CLONE_URL="postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/${CLONE_DB}"
KEEP_CLONE="${ATLAS_SYNAPSE_KEEP_M3_CLONE:-1}"
REPORT_DIR="${ROOT}/docs/validation"
REPORT_JSON="${REPORT_DIR}/milestone-m3-rehearsal-report.json"
PCA_CSV="${PCA_CATALOG_CSV:-/srv/satellite/apps/gcp-pca/src/data/source/gcp-pca-exam-style-corrected.csv}"

if [[ ! -f "$DUMP" ]]; then
  echo "Missing dump: $DUMP" >&2
  exit 1
fi

case "$CLONE_DB" in
  atlas_synapse|atlas_synapse_backup_inspect|semantic_memory_test|atlas_synapse_learning_clone|atlas_synapse_learning_remediation)
    echo "Refusing reserved database name: $CLONE_DB" >&2
    exit 1
    ;;
esac

mkdir -p "$REPORT_DIR"

echo "==> [M3] Creating isolated cutover clone ${CLONE_DB} on ${CONTAINER}"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS ${CLONE_DB} WITH (FORCE);"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE ${CLONE_DB} OWNER semantic_memory;"

echo "==> [M3] Restoring verified production dump into clone"
docker cp "$DUMP" "${CONTAINER}:/tmp/atlas_synapse_m3.dump"
docker exec "$CONTAINER" pg_restore \
  -U semantic_memory \
  -d "$CLONE_DB" \
  --no-owner \
  --no-acl \
  --role=semantic_memory \
  --exit-on-error \
  /tmp/atlas_synapse_m3.dump

cd "$ROOT"
# shellcheck disable=SC1091
. .venv/bin/activate
unset ATLAS_SYNAPSE_TEST_MODE || true
export DATABASE_URL="$CLONE_URL"
python - <<'PY'
from semantic_memory.db_safety import assert_not_production_database, parse_database_url
import os
url = os.environ["DATABASE_URL"]
parsed = parse_database_url(url)
assert parsed.database != "atlas_synapse"
assert_not_production_database(url, context="m3 cutover clone")
print("m3 clone url ok:", parsed.database)
PY

echo "==> [M3] Pre-migrate manifests + content hashes"
PRE_JSON=$(mktemp)
DATABASE_URL="$CLONE_URL" PYTHONPATH=src python "$ROOT/scripts/m3_cutover_rehearsal.py" \
  --phase pre-migrate --out "$PRE_JSON"

echo "==> [M3] Snapshot clone for DB rollback drill (pg_dump)"
ROLLBACK_DUMP="/tmp/${CLONE_DB}_pre_migrate.dump"
docker exec "$CONTAINER" pg_dump -U semantic_memory -Fc -d "$CLONE_DB" \
  -f "/tmp/m3_pre_migrate.dump"
docker cp "${CONTAINER}:/tmp/m3_pre_migrate.dump" "$ROLLBACK_DUMP"

echo "==> [M3] Alembic upgrade head on clone (not production)"
alembic upgrade head

echo "==> [M3] Post-migrate verification, ontology, smoke, rollback drill"
DATABASE_URL="$CLONE_URL" \
PCA_CSV="$PCA_CSV" \
M3_PRE_JSON="$PRE_JSON" \
M3_ROLLBACK_DUMP="$ROLLBACK_DUMP" \
M3_CONTAINER="$CONTAINER" \
M3_CLONE_DB="$CLONE_DB" \
M3_REPORT_JSON="$REPORT_JSON" \
PYTHONPATH=src python "$ROOT/scripts/m3_cutover_rehearsal.py" --phase rehearse

if [[ "$KEEP_CLONE" != "1" ]]; then
  echo "==> [M3] Dropping clone ${CLONE_DB}"
  docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS ${CLONE_DB} WITH (FORCE);"
else
  echo "==> [M3] Keeping clone ${CLONE_DB}"
fi
docker exec "$CONTAINER" rm -f /tmp/atlas_synapse_m3.dump /tmp/m3_pre_migrate.dump || true
rm -f "$PRE_JSON" || true
echo "[M3] Rehearsal complete; production untouched."
echo "Report: ${REPORT_JSON}"
