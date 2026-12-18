#!/usr/bin/env bash
# Restore the verified emergency dump into an isolated local clone, migrate to
# current next head, run the PCA hierarchy prepare/commit bench, then DROP the
# clone. Never targets production atlas_synapse / timescale.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${ATLAS_SYNAPSE_LOCAL_PG_CONTAINER:-atlas-synapse-postgres-1}"
CLONE_DB="${ATLAS_SYNAPSE_PCA_CLONE_DB:-atlas_synapse_pca_clone}"
DUMP="${ATLAS_SYNAPSE_PCA_DUMP:-/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z/atlas_synapse-20261218T192431Z.dump}"
CLONE_URL="postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/${CLONE_DB}"

if [[ ! -f "$DUMP" ]]; then
  echo "Missing dump: $DUMP" >&2
  exit 1
fi

# Refuse production targets.
case "$CLONE_DB" in
  atlas_synapse|atlas_synapse_backup_inspect)
    echo "Refusing production-reserved database name: $CLONE_DB" >&2
    exit 1
    ;;
esac

echo "==> Creating isolated clone DB ${CLONE_DB} on ${CONTAINER}"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS ${CLONE_DB} WITH (FORCE);"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE ${CLONE_DB} OWNER semantic_memory;"

echo "==> Restoring dump (no-owner) into clone"
docker cp "$DUMP" "${CONTAINER}:/tmp/atlas_synapse_pca.dump"
docker exec "$CONTAINER" pg_restore \
  -U semantic_memory \
  -d "$CLONE_DB" \
  --no-owner \
  --no-acl \
  --role=semantic_memory \
  --exit-on-error \
  /tmp/atlas_synapse_pca.dump

echo "==> Pre-migrate counts"
docker exec "$CONTAINER" psql -U semantic_memory -d "$CLONE_DB" -c \
  "SELECT (SELECT count(*) FROM entity) AS entities, (SELECT count(*) FROM statement) AS statements, (SELECT version_num FROM alembic_version) AS alembic;"

echo "==> Alembic upgrade to head on clone (not production)"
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
assert_not_production_database(url, context="pca clone migrate")
print("clone url ok:", parsed.database)
PY
alembic upgrade head

echo "==> PCA hierarchy prepare/commit bench on clone"
PYTHONPATH=src python - <<'PY'
from __future__ import annotations

import time
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from semantic_memory.config import Settings
from semantic_memory.db_safety import assert_not_production_database
from semantic_memory.models import ActorType
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    PlanEntityIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
import os

url = os.environ["DATABASE_URL"]
assert_not_production_database(url, context="pca clone bench")
engine = create_engine(url, future=True)
Session = sessionmaker(bind=engine, autoflush=False, future=True)
session = Session()
try:
    ActorService(session).ensure(ActorEnsureRequest(key="pca-bench", actor_type=ActorType.AGENT))
    session.commit()
    suffix = uuid.uuid4().hex[:8]
    section_count, concept_count, edge_count = 6, 88, 199
    entities = [
        PlanEntityIntent(
            client_item_id=f"sec-{i}",
            canonical_name=f"PCA Section {i} {suffix}",
            class_key="Document",
        )
        for i in range(section_count)
    ] + [
        PlanEntityIntent(
            client_item_id=f"concept-{i}",
            canonical_name=f"PCA Concept {i} {suffix}",
            class_key="Document",
        )
        for i in range(concept_count)
    ]
    statements = [
        PlanStatementIntent(
            client_item_id=f"rel-{i}",
            subject_client_item_id=f"concept-{i % concept_count}",
            predicate_key="relatedTo",
            object_client_item_id=f"sec-{(i // concept_count) % section_count}",
        )
        for i in range(edge_count)
    ]
    service = MutationPlanService(session, settings=Settings())
    t0 = time.perf_counter()
    view = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="pca-bench",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=entities,
            statements=statements,
        )
    )
    session.commit()
    elapsed = time.perf_counter() - t0
    assert view.status == ExecutionPlanStatus.COMMITTED, view
    assert len(view.client_id_map) == section_count + concept_count + edge_count
    entities_n = session.execute(text("SELECT count(*) FROM entity")).scalar()
    statements_n = session.execute(text("SELECT count(*) FROM statement")).scalar()
    print(
        f"PCA_CLONE_BENCH_OK status={view.status.value} "
        f"mapped={len(view.client_id_map)} elapsed_s={elapsed:.3f} "
        f"entities={entities_n} statements={statements_n}"
    )
finally:
    session.close()
    engine.dispose()
PY

echo "==> Dropping isolated clone ${CLONE_DB}"
docker exec "$CONTAINER" psql -U semantic_memory -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS ${CLONE_DB} WITH (FORCE);"
docker exec "$CONTAINER" rm -f /tmp/atlas_synapse_pca.dump || true
echo "PCA clone bench complete; production untouched."
