"""Durable Learning catalog import — classification, batching, idempotency."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.enums import ActorType
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning.catalog_classify import (
    classify_knowledge_label,
    derive_knowledge_for_row,
    is_clean_knowledge_label,
)
from semantic_memory.services.learning.catalog_import import LearningCatalogImporter
from semantic_memory.seeding.learning_ontology import ensure_learning_ontology

FIXTURES = Path(__file__).parent / "fixtures"
MINI_CSV = FIXTURES / "learning_mini_catalog.csv"
CASE_STUDY = FIXTURES / "learning_case_study.json"


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
    )


def _catalog_ids(prefix: str) -> tuple[str, str, str | None]:
    """Unique catalog/curriculum names avoid AMBIGUOUS collisions on shared test DB."""
    catalog_id = f"{prefix}-{uuid.uuid4().hex[:8]}"
    return catalog_id, f"Curriculum {catalog_id}", f"Certification {catalog_id}"


def test_classify_intrinsic_nature_unit() -> None:
    assert is_clean_knowledge_label("Elasticity")
    assert not is_clean_knowledge_label("How can this application tolerate a regional failure?")
    assert classify_knowledge_label("Elasticity")[1] == "Concept"
    assert classify_knowledge_label("Kubernetes")[1] == "Technology"
    assert classify_knowledge_label("Google Cloud Run")[1] == "Technology"
    assert classify_knowledge_label("Explain the difference between Pods and Nodes")[1] == (
        "LearningObjective"
    )

    cand, kind = derive_knowledge_for_row(
        chapter="GKE",
        slide="12",
        slide_title="Kubernetes Concepts",
        source_prompt="Pods run workloads on Nodes across a cluster during peak",
    )
    assert kind == "assessment_question"
    assert cand is not None
    assert cand.canonical_name == "Kubernetes"
    assert cand.class_key == "Technology"
    assert cand.knowledge_key == "tech:kubernetes"


def test_catalog_import_batches_and_classifies(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    importer = LearningCatalogImporter(db_session, entity_batch_size=3)
    case_study = json.loads(CASE_STUDY.read_text())
    # Align case-study keys with what mini catalog actually produces.
    case_study["knowledge_keys"] = [
        "label:elasticity",
        "label:availability",
        "tech:kubernetes",
    ]
    catalog_id, curriculum_name, certification_name = _catalog_ids("mini-pca")
    result = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="mini-v1",
        curriculum_name=curriculum_name,
        certification_name=certification_name,
        case_study=case_study,
    )
    assert result.outcome == "imported"
    assert result.source_rows == 6
    # Many prompts → fewer ULKM entities
    assert result.unique_knowledge_entities < result.source_rows
    assert result.assessment_records >= 1
    assert result.covers_knowledge_statements == 0
    assert "Document" not in result.class_distribution
    assert result.class_distribution.get("Concept", 0) >= 1
    assert result.timings.learning_commit_s > 0
    assert result.timings.entity_commit_s > 0

    # No Document-typed catalog knowledge entities
    doc_targets = db_session.execute(
        text(
            """
            SELECT count(*) FROM learning_scope_node n
            JOIN entity_type et ON et.entity_id = n.target_entity_id
            JOIN ontology_class c ON c.id = et.class_id
            WHERE n.scope_id = :scope AND n.node_type = 'target' AND c.key = 'Document'
            """
        ),
        {"scope": result.scope_id},
    ).scalar_one()
    assert int(doc_targets) == 0

    # Provenance revision present
    assert result.source_revision_id is not None
    assert result.source_id is not None

    # Case-study group exists
    labels = db_session.execute(
        text(
            """
            SELECT label FROM learning_scope_node
            WHERE scope_id = :scope AND node_type = 'group'
            """
        ),
        {"scope": result.scope_id},
    ).scalars().all()
    assert any("Case study" in (label or "") or "Regional" in (label or "") for label in labels)


def test_catalog_import_true_idempotency(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    importer = LearningCatalogImporter(db_session)
    catalog_id, curriculum_name, certification_name = _catalog_ids("idem-pca")
    first = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="idem-v1",
        curriculum_name=curriculum_name,
        certification_name=certification_name,
    )
    assert first.outcome == "imported"
    entity_count_1 = db_session.execute(text("SELECT count(*) FROM entity")).scalar_one()
    node_count_1 = db_session.execute(
        text("SELECT count(*) FROM learning_scope_node WHERE scope_id = :s"),
        {"s": first.scope_id},
    ).scalar_one()
    stmt_count_1 = db_session.execute(text("SELECT count(*) FROM statement")).scalar_one()

    second = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="idem-v1",
        curriculum_name=curriculum_name,
        certification_name=certification_name,
    )
    assert second.outcome == "reused"
    assert second.scope_id == first.scope_id
    assert db_session.execute(text("SELECT count(*) FROM entity")).scalar_one() == entity_count_1
    assert (
        db_session.execute(
            text("SELECT count(*) FROM learning_scope_node WHERE scope_id = :s"),
            {"s": first.scope_id},
        ).scalar_one()
        == node_count_1
    )
    assert db_session.execute(text("SELECT count(*) FROM statement")).scalar_one() == stmt_count_1


def test_catalog_import_version_conflict_on_changed_content(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    importer = LearningCatalogImporter(db_session)
    catalog_id, curriculum_name, certification_name = _catalog_ids("conflict-pca")
    importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="c-v1",
        curriculum_name=curriculum_name,
        certification_name=certification_name,
    )
    rows = list(__import__("csv").DictReader(MINI_CSV.open(encoding="utf-8-sig")))
    rows[0]["source_prompt"] = "Elasticity MODIFIED"
    with pytest.raises(ValidationFailedError, match="different content hash"):
        importer.import_rows(
            rows,
            actor_key="writer",
            catalog_id=catalog_id,
            version="c-v1",
            curriculum_name=curriculum_name,
            certification_name=certification_name,
        )


def test_catalog_import_new_version_reuses_knowledge(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    importer = LearningCatalogImporter(db_session)
    catalog_id, curriculum_name, certification_name = _catalog_ids("ver-pca")
    v1 = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="ver-v1",
        curriculum_name=curriculum_name,
        certification_name=certification_name,
    )
    entity_count_1 = db_session.execute(text("SELECT count(*) FROM entity")).scalar_one()
    v2 = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="ver-v2",
        curriculum_name=curriculum_name,
        certification_name=certification_name,
    )
    assert v2.outcome == "imported"
    assert v2.scope_id != v1.scope_id
    assert v2.curriculum_entity_id == v1.curriculum_entity_id
    # Knowledge entities reused via external_ref; only new scope/nodes (+ maybe none)
    entity_count_2 = db_session.execute(text("SELECT count(*) FROM entity")).scalar_one()
    assert entity_count_2 == entity_count_1
    assert v2.entity_reuse_count >= v1.unique_knowledge_entities


def test_two_curricula_share_canonical_knowledge(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    importer = LearningCatalogImporter(db_session)
    a_id, a_name, _ = _catalog_ids("share-a")
    b_id, b_name, _ = _catalog_ids("share-b")
    a = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=a_id,
        version="v1",
        curriculum_name=a_name,
        certification_name=None,
    )
    b = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=b_id,
        version="v1",
        curriculum_name=b_name,
        certification_name=None,
    )
    assert a.curriculum_entity_id != b.curriculum_entity_id
    from semantic_memory.repositories.entities import EntityRepository
    from semantic_memory.services.learning.catalog_classify import (
        SOURCE_SYSTEM,
        knowledge_external_id,
    )

    repo = EntityRepository(db_session)
    k8s = repo.find_by_external_reference(
        source_system=SOURCE_SYSTEM, external_id=knowledge_external_id("tech:kubernetes")
    )
    assert k8s is not None
    targets_b = set(
        db_session.execute(
            text(
                """
                SELECT DISTINCT target_entity_id FROM learning_scope_node
                WHERE scope_id = :s AND target_entity_id IS NOT NULL
                """
            ),
            {"s": b.scope_id},
        ).scalars().all()
    )
    targets_a = set(
        db_session.execute(
            text(
                """
                SELECT DISTINCT target_entity_id FROM learning_scope_node
                WHERE scope_id = :s AND target_entity_id IS NOT NULL
                """
            ),
            {"s": a.scope_id},
        ).scalars().all()
    )
    assert k8s.id in targets_a
    assert k8s.id in targets_b
    assert targets_a & targets_b


def test_rollback_after_injected_failure(db_session: Session) -> None:
    """Failed Learning tree commit must not publish a partial curriculum."""
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    importer = LearningCatalogImporter(db_session)
    # Force failure by publishing with no targets via commit_scope_tree directly
    from semantic_memory.services.learning.service import LearningService
    from semantic_memory.services.mutation_plan import MutationPlanService
    from semantic_memory.schemas.execution_plans import PlanEntityIntent, PrepareConstructedRequest
    from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus

    view = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="c",
                    canonical_name=f"Fail Curriculum {uuid.uuid4().hex[:6]}",
                    class_key="Curriculum",
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED
    curriculum_id = view.client_id_map["c"]
    scope_id = uuid.uuid4()
    svc = LearningService(db_session)
    with pytest.raises(ValidationFailedError, match="at least one assessable target"):
        svc.commit_scope_tree(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum_id,
            scope_id=scope_id,
            intent={"op": "fail"},
            actions=[
                {
                    "type": "upsert_scope",
                    "row": {
                        "id": str(scope_id),
                        "curriculum_entity_id": str(curriculum_id),
                        "version": "fail-v1",
                        "publication_status": "draft",
                        "readiness_policy_version": "v1",
                        "duplicate_weight_mode": "sum",
                    },
                },
                {
                    "type": "upsert_node",
                    "row": {
                        "id": str(uuid.uuid4()),
                        "scope_id": str(scope_id),
                        "parent_node_id": None,
                        "target_entity_id": None,
                        "label": "Empty root",
                        "node_type": "group",
                        "sort_order": 0,
                        "mandatory": False,
                    },
                },
                {
                    "type": "publish_scope",
                    "scope_id": str(scope_id),
                    "published_at": "2026-12-18T00:00:00+00:00",
                },
            ],
        )
    # Nothing published
    published = db_session.execute(
        text(
            """
            SELECT count(*) FROM learning_scope
            WHERE curriculum_entity_id = :c AND publication_status = 'published'
            """
        ),
        {"c": curriculum_id},
    ).scalar_one()
    assert int(published) == 0
    _ = importer
