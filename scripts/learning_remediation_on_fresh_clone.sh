#!/usr/bin/env bash
# Fresh production-clone for Milestone L durable-ingestion remediation.
# Keeps atlas_synapse_learning_clone untouched for comparison.
# Never targets production atlas_synapse.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${ATLAS_SYNAPSE_LOCAL_PG_CONTAINER:-atlas-synapse-postgres-1}"
CLONE_DB="${ATLAS_SYNAPSE_LEARNING_REMEDIATION_DB:-atlas_synapse_learning_remediation}"
DUMP="${ATLAS_SYNAPSE_PCA_DUMP:-/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z/atlas_synapse-20261218T192431Z.dump}"
CLONE_URL="postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/${CLONE_DB}"
KEEP_CLONE="${ATLAS_SYNAPSE_KEEP_LEARNING_REMEDIATION_CLONE:-1}"
REPORT_DIR="${ROOT}/docs/validation"
REPORT_JSON="${REPORT_DIR}/milestone-l-remediation-report.json"
PCA_CSV="${PCA_CATALOG_CSV:-/srv/satellite/apps/gcp-pca/src/data/source/gcp-pca-exam-style-corrected.csv}"

if [[ ! -f "$DUMP" ]]; then
  echo "Missing dump: $DUMP" >&2
  exit 1
fi

case "$CLONE_DB" in
  atlas_synapse|atlas_synapse_backup_inspect|semantic_memory_test|atlas_synapse_learning_clone)
    echo "Refusing reserved / comparison database name: $CLONE_DB" >&2
    exit 1
    ;;
esac

mkdir -p "$REPORT_DIR"

echo "==> Creating fresh remediation clone ${CLONE_DB} (prior learning_clone kept)"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS ${CLONE_DB} WITH (FORCE);"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE ${CLONE_DB} OWNER semantic_memory;"

echo "==> Restoring dump into remediation clone"
docker cp "$DUMP" "${CONTAINER}:/tmp/atlas_synapse_learning_remediation.dump"
docker exec "$CONTAINER" pg_restore \
  -U semantic_memory \
  -d "$CLONE_DB" \
  --no-owner \
  --no-acl \
  --role=semantic_memory \
  --exit-on-error \
  /tmp/atlas_synapse_learning_remediation.dump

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
assert_not_production_database(url, context="learning remediation clone migrate")
print("remediation clone url ok:", parsed.database)
PY

echo "==> Alembic upgrade head on remediation clone"
alembic upgrade head

echo "==> Pre-import fingerprint counts"
docker exec "$CONTAINER" psql -U semantic_memory -d "$CLONE_DB" -c \
  "SELECT (SELECT count(*) FROM entity) AS entities,
          (SELECT count(*) FROM statement) AS statements,
          (SELECT version_num FROM alembic_version) AS alembic;"

echo "==> Durable catalog import + idempotency suite"
PCA_CSV="$PCA_CSV" REPORT_JSON="$REPORT_JSON" PYTHONPATH=src python \
  "$ROOT/scripts/learning_l_remediation_validation.py"

if [[ "$KEEP_CLONE" != "1" ]]; then
  echo "==> Dropping remediation clone ${CLONE_DB}"
  docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS ${CLONE_DB} WITH (FORCE);"
else
  echo "==> Keeping remediation clone ${CLONE_DB}"
fi
docker exec "$CONTAINER" rm -f /tmp/atlas_synapse_learning_remediation.dump || true
echo "Remediation validation complete; production untouched; learning_clone preserved."
echo "Report: ${REPORT_JSON}"
