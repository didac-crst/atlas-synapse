"""B7 minimum: catalog/source paths must not silently overwrite independent knowledge."""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from semantic_memory.models import ActorType, Statement
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus, StatementStatus
from semantic_memory.models.learning import LearningItem
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.entities import ExternalReferenceInput
from semantic_memory.schemas.execution_plans import (
    PlanEntityIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.learning import UpsertLearningItemRequest
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning.catalog_import import LearningCatalogImporter
from semantic_memory.services.learning.service import LearningService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.seeding.learning_ontology import ensure_learning_ontology
from tests.test_learning import _create_entity, _ensure_learner_actor

FIXTURES = Path(__file__).parent / "fixtures"
MINI_CSV = FIXTURES / "learning_mini_catalog.csv"


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
    )


def test_b7_cross_source_name_link_disabled_by_default(db_session: Session) -> None:
    """Name→external_ref claim is gated OFF unless explicitly opted in."""
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    name = f"B7 Tech {uuid.uuid4().hex[:8]}"
    indie = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="t1",
                    canonical_name=name,
                    class_key="Technology",
                )
            ],
        )
    )
    assert indie.status == ExecutionPlanStatus.COMMITTED, (
        indie.blockers,
        indie.error_message,
    )
    indie_id = indie.client_id_map["t1"]

    pending = [
        PlanEntityIntent(
            client_item_id="catalog-t1",
            canonical_name=name,
            class_key="Technology",
            external_reference=ExternalReferenceInput(
                source_system="gcp-pca-catalog",
                external_id=f"tech:{uuid.uuid4().hex[:8]}",
            ),
        )
    ]
    off = LearningCatalogImporter(db_session)
    assert off._link_unique_name_matches(pending) == 0
    assert (
        EntityRepository(db_session).find_by_external_reference(
            source_system=pending[0].external_reference.source_system,
            external_id=pending[0].external_reference.external_id,
        )
        is None
    )

    on = LearningCatalogImporter(db_session, allow_cross_source_name_link=True)
    assert on._link_unique_name_matches(pending) == 1
    linked = EntityRepository(db_session).find_by_external_reference(
        source_system=pending[0].external_reference.source_system,
        external_id=pending[0].external_reference.external_id,
    )
    assert linked is not None
    assert linked.id == indie_id


def test_b7_independent_statement_survives_catalog_import(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    created = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="doc",
                    canonical_name=f"B7 Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="doc",
                    predicate_key="description",
                    object_string="independently-asserted-value",
                )
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED
    stmt_id = created.client_id_map["s1"]

    catalog_id = f"b7-stmt-{uuid.uuid4().hex[:8]}"
    LearningCatalogImporter(db_session).import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="v1",
        curriculum_name=f"B7 {catalog_id}",
        certification_name=None,
    )

    row = db_session.get(Statement, stmt_id)
    assert row is not None
    assert row.status == StatementStatus.ASSERTED.value
    assert row.object_string == "independently-asserted-value"


def test_b7_personal_learning_item_untouched_by_catalog_import(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    item = LearningService(db_session).upsert_item(
        UpsertLearningItemRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            target_entity_id=target,
            priority=7,
        )
    )
    before = db_session.get(LearningItem, item.learning_item_id)
    assert before is not None
    before_priority = before.priority
    before_updated = before.updated_at

    catalog_id = f"b7-item-{uuid.uuid4().hex[:8]}"
    LearningCatalogImporter(db_session).import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="v1",
        curriculum_name=f"B7 {catalog_id}",
        certification_name=None,
        publish=True,
    )
    LearningCatalogImporter(db_session).import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="v2",
        curriculum_name=f"B7 {catalog_id}",
        certification_name=None,
        publish=True,
    )
    db_session.refresh(before)
    assert before.priority == before_priority
    assert before.updated_at == before_updated
