"""Final Milestone L closure checks: provenance, cross-source identity, recovery."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.enums import ActorType, CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.entities import ExternalReferenceInput
from semantic_memory.schemas.execution_plans import PlanEntityIntent, PrepareConstructedRequest
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning.catalog_classify import SOURCE_SYSTEM, knowledge_external_id
from semantic_memory.services.learning.catalog_import import LearningCatalogImporter
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.seeding.learning_ontology import ensure_learning_ontology

FIXTURES = Path(__file__).parent / "fixtures"
MINI_CSV = FIXTURES / "learning_mini_catalog.csv"
PCA_CSV = Path("/srv/satellite/apps/gcp-pca/src/data/source/gcp-pca-exam-style-corrected.csv")


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
    )


def test_provenance_retrieval_and_full_pca_reconciliation(db_session: Session) -> None:
    if not PCA_CSV.is_file():
        pytest.skip("PCA CSV not available on this host")
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    catalog_id = f"closure-pca-{uuid.uuid4().hex[:8]}"
    importer = LearningCatalogImporter(db_session)
    result = importer.import_csv(
        PCA_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="closure-v1",
        curriculum_name=f"GCP PCA Closure {catalog_id}",
        certification_name=f"GCP PCA Cert {catalog_id}",
    )
    assert result.outcome == "imported"
    assert result.source_id is not None
    assert result.source_revision_id is not None

    retrieved = importer.retrieve_catalog_records(
        source_id=result.source_id, revision_id=result.source_revision_id
    )
    assert retrieved["record_count"] == 319
    assert retrieved["revision_id"] == str(result.source_revision_id)
    sample = next(
        r for r in retrieved["records"] if r.get("material_kind") == "assessment_question"
    )
    assert sample["source_record_id"]
    assert sample["knowledge_entity_id"]
    assert sample.get("rewritten_question") or sample.get("source_prompt")

    recon = importer.reconcile_catalog_records(source_id=result.source_id)
    assert recon["record_count"] == 319
    assert recon["mapped_count"] == 319
    assert recon["unmapped_count"] == 0
    assert recon["ambiguous_count"] == 0
    assert recon["assessment_mapped"] == 271
    assert recon["knowledge_label_mapped"] == 48
    # Many assessment records share knowledge targets
    assert recon["knowledge_targets_with_multi_records"]


def test_cross_source_canonical_kubernetes_reuse(db_session: Session) -> None:
    """Independent CKA source establishes Kubernetes; PCA catalog reuses by name+class."""
    from semantic_memory.repositories.entities import EntityRepository
    from semantic_memory.repositories.ontology import OntologyRepository

    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)

    repo = EntityRepository(db_session)
    ontology = OntologyRepository(db_session)
    tech = ontology.get_class_by_key(namespace_key="core", class_key="Technology")
    assert tech is not None

    cka_ext = ExternalReferenceInput(
        source_system="cka-curriculum",
        external_id="cluster-management/nodes/kubernetes",
    )
    existing = repo.find_by_external_reference(
        source_system=cka_ext.source_system, external_id=cka_ext.external_id
    )
    if existing is not None:
        cka_entity_id = existing.id
    else:
        # Prefer exact Technology named Kubernetes if already present (shared test DB).
        named = repo.find_by_canonical_name("Kubernetes", class_id=tech.id)
        if named:
            cka_entity_id = named[0].id
            if repo.find_by_external_reference(
                source_system=cka_ext.source_system, external_id=cka_ext.external_id
            ) is None:
                repo.add_external_reference(
                    entity_id=cka_entity_id,
                    source_system=cka_ext.source_system,
                    external_id=cka_ext.external_id,
                )
                db_session.flush()
        else:
            view = MutationPlanService(db_session).prepare_constructed(
                PrepareConstructedRequest(
                    actor_key="writer",
                    request_id=uuid.uuid4(),
                    idempotency_key=str(uuid.uuid4()),
                    commit_policy=CommitPolicy.AUTO,
                    entities=[
                        PlanEntityIntent(
                            client_item_id="k8s",
                            canonical_name="Kubernetes",
                            class_key="Technology",
                            external_reference=cka_ext,
                        )
                    ],
                )
            )
            assert view.status == ExecutionPlanStatus.COMMITTED, (
                view.blockers,
                view.error_message,
            )
            cka_entity_id = view.client_id_map["k8s"]

    before = db_session.execute(
        text(
            """
            SELECT count(*) FROM entity e
            JOIN entity_type et ON et.entity_id = e.id
            JOIN ontology_class c ON c.id = et.class_id
            WHERE e.status = 'active' AND c.key = 'Technology'
              AND lower(e.canonical_name) = 'kubernetes'
            """
        )
    ).scalar_one()

    catalog_id = f"cross-src-pca-{uuid.uuid4().hex[:8]}"
    # Explicit opt-in: identity reuse experiment only. Does not authorize overwrite
    # of independently asserted statements (B7 / next-architecture).
    importer = LearningCatalogImporter(db_session, allow_cross_source_name_link=True)
    result = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="v1",
        curriculum_name=f"Cross-source PCA {catalog_id}",
        certification_name=None,
    )
    assert result.outcome == "imported"

    targets = set(
        db_session.execute(
            text(
                """
                SELECT target_entity_id FROM learning_scope_node
                WHERE scope_id = :s AND target_entity_id IS NOT NULL
                """
            ),
            {"s": result.scope_id},
        ).scalars().all()
    )
    assert cka_entity_id in targets
    after = db_session.execute(
        text(
            """
            SELECT count(*) FROM entity e
            JOIN entity_type et ON et.entity_id = e.id
            JOIN ontology_class c ON c.id = et.class_id
            WHERE e.status = 'active' AND c.key = 'Technology'
              AND lower(e.canonical_name) = 'kubernetes'
            """
        )
    ).scalar_one()
    assert int(after) == int(before) == 1
    # Reuse must not depend only on gcp-pca-catalog external_ref existing beforehand.
    assert repo.find_by_external_reference(
        source_system="cka-curriculum",
        external_id="cluster-management/nodes/kubernetes",
    ).id == cka_entity_id
    _ = knowledge_external_id  # imported for documentation of catalog key space


def test_interrupted_import_recovery_no_partial_publish(db_session: Session) -> None:
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)
    importer = LearningCatalogImporter(db_session)

    catalog_id = f"interrupt-pca-{uuid.uuid4().hex[:8]}"
    partial = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="int-v1",
        curriculum_name=f"Interrupt PCA {catalog_id}",
        commit_learning_tree=False,
    )
    assert partial.outcome == "entities_committed"
    assert partial.scope_id is None
    assert partial.details.get("interrupted_before_learning_tree") is True
    assert partial.details["atomicity"]["whole_import_atomic"] is False
    assert partial.details["atomicity"]["curriculum_publication_atomic"] is True

    published = db_session.execute(
        text(
            """
            SELECT count(*) FROM learning_scope ls
            JOIN external_reference er ON er.entity_id = ls.curriculum_entity_id
            WHERE er.source_system = :sys AND er.external_id = :ext
              AND ls.publication_status = 'published'
            """
        ),
        {"sys": SOURCE_SYSTEM, "ext": f"curriculum:{catalog_id}"},
    ).scalar_one()
    assert int(published) == 0

    entity_count = db_session.execute(text("SELECT count(*) FROM entity")).scalar_one()

    resumed = importer.import_csv(
        MINI_CSV,
        actor_key="writer",
        catalog_id=catalog_id,
        version="int-v1",
        curriculum_name=f"Interrupt PCA {catalog_id}",
        commit_learning_tree=True,
    )
    assert resumed.outcome == "imported"
    assert resumed.scope_id is not None
    assert resumed.entity_reuse_count >= partial.unique_knowledge_entities
    assert db_session.execute(text("SELECT count(*) FROM entity")).scalar_one() == entity_count

    scope = db_session.execute(
        text("SELECT publication_status FROM learning_scope WHERE id = :id"),
        {"id": resumed.scope_id},
    ).scalar_one()
    assert scope == "published"


def test_concurrent_identical_import_no_duplicate_published(engine) -> None:
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        _ensure_writer(setup)
        ensure_learning_ontology(setup)
        setup.commit()
    finally:
        setup.close()

    outcomes: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()

    catalog_id = f"concurrent-pca-{uuid.uuid4().hex[:8]}"
    curriculum_name = f"Concurrent PCA {catalog_id}"

    def _run() -> None:
        session = SessionLocal()
        try:
            importer = LearningCatalogImporter(session)
            result = importer.import_csv(
                MINI_CSV,
                actor_key="writer",
                catalog_id=catalog_id,
                version="c-v1",
                curriculum_name=curriculum_name,
                certification_name=None,
            )
            session.commit()
            with lock:
                outcomes.append(result.outcome)
        except Exception as exc:  # noqa: BLE001
            session.rollback()
            with lock:
                errors.append(type(exc).__name__ + ":" + str(exc)[:120])
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_run) for _ in range(2)]
        for fut in as_completed(futures):
            fut.result()

    check = SessionLocal()
    try:
        scopes = check.execute(
            text(
                """
                SELECT count(*) FROM learning_scope ls
                JOIN external_reference er ON er.entity_id = ls.curriculum_entity_id
                WHERE er.source_system = :sys
                  AND er.external_id = :ext
                  AND ls.version = 'c-v1'
                """
            ),
            {"sys": SOURCE_SYSTEM, "ext": f"curriculum:{catalog_id}"},
        ).scalar_one()
        published = check.execute(
            text(
                """
                SELECT count(*) FROM learning_scope ls
                JOIN external_reference er ON er.entity_id = ls.curriculum_entity_id
                WHERE er.source_system = :sys
                  AND er.external_id = :ext
                  AND ls.publication_status = 'published'
                """
            ),
            {"sys": SOURCE_SYSTEM, "ext": f"curriculum:{catalog_id}"},
        ).scalar_one()
        k8s = check.execute(
            text(
                """
                SELECT count(*) FROM entity e
                JOIN entity_type et ON et.entity_id = e.id
                JOIN ontology_class c ON c.id = et.class_id
                WHERE e.status = 'active' AND c.key = 'Technology'
                  AND lower(e.canonical_name) = 'kubernetes'
                """
            )
        ).scalar_one()
    finally:
        check.close()

    assert int(scopes) == 1
    assert int(published) <= 1
    assert int(k8s) == 1
    # At least one success; the other may reuse or error — no duplicate curriculum version.
    assert outcomes.count("imported") + outcomes.count("reused") >= 1
    assert len(outcomes) + len(errors) == 2


def test_idempotent_plan_replay_same_idempotency_key(db_session: Session) -> None:
    """Ambiguous-timeout style: same actor+idempotency+payload returns prior plan."""
    _ensure_writer(db_session)
    ensure_learning_ontology(db_session)
    plans = MutationPlanService(db_session)
    key = f"timeout-replay-{uuid.uuid4()}"
    entities = [
        PlanEntityIntent(
            client_item_id="e1",
            canonical_name=f"Timeout Concept {uuid.uuid4().hex[:6]}",
            class_key="Concept",
        )
    ]
    first = plans.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=key,
            commit_policy=CommitPolicy.AUTO,
            entities=entities,
        )
    )
    assert first.status == ExecutionPlanStatus.COMMITTED
    second = plans.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=key,
            commit_policy=CommitPolicy.AUTO,
            entities=entities,
        )
    )
    assert second.plan_id == first.plan_id
    assert second.status == ExecutionPlanStatus.COMMITTED
