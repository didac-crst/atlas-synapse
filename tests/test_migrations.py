"""Migration and seed tests."""

from __future__ import annotations

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.seeding.bootstrap import bootstrap_system_ontology
from semantic_memory.seeding.claim_ontology import (
    CLAIM_BINDING_PREDICATE_KEYS,
    CLAIM_CLASS_KEY,
)
from semantic_memory.seeding.ontology import (
    CORE_CLASSES,
    CORE_INHERITANCE,
    CORE_NAMESPACE_KEY,
    CORE_PREDICATES,
    seed_core_ontology,
    stable_seed_id,
)


def test_fresh_database_migrates_from_zero(alembic_cfg: Config) -> None:
    engine = create_engine(alembic_cfg.get_main_option("sqlalchemy.url"), future=True)
    command.downgrade(alembic_cfg, "base")
    inspector = inspect(engine)
    assert "entity" not in inspector.get_table_names()

    command.upgrade(alembic_cfg, "head")
    inspector = inspect(engine)
    required_tables = {
        "ontology_namespace",
        "ontology_class",
        "ontology_class_revision",
        "ontology_class_parent",
        "ontology_predicate",
        "ontology_predicate_revision",
        "ontology_predicate_domain",
        "ontology_predicate_range",
        "ontology_constraint",
        "ontology_alias",
        "entity",
        "entity_type",
        "entity_alias",
        "statement",
        "statement_qualifier",
        "source",
        "source_content_revision",
        "source_system_registry",
        "source_system_alias",
        "source_identity_conflict",
        "statement_evidence",
        "external_reference",
        "ontology_proposal",
        "ontology_gate_result",
        "ontology_change",
        "ingestion_batch",
        "operation_log",
        "idempotency_record",
        "conflict",
        "actor",
        "embedding",
        "llm_call_log",
        "agent_feedback",
        "ontology_semantic_review",
        "ontology_semantic_challenge",
        "memory_quality_issue",
        "knowledge_ingestion",
        "knowledge_candidate",
        "knowledge_candidate_dependency",
        "knowledge_ingestion_clarification",
        "knowledge_ingestion_effect",
        "time_event",
        "time_event_entity",
        "learning_scope",
        "learning_scope_node",
        "learning_enrollment",
        "learning_item",
        "learning_assessment",
        "learning_assessment_result",
        "consumer_request_event",
        "usage_daily_aggregate",
        "usage_telemetry_status",
    }
    assert required_tables.issubset(set(inspector.get_table_names()))

    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "p1a2b3c4d5e6"
        provenance_col = conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'learning_assessment_result' "
                "AND column_name = 'mastery_policy_provenance'"
            )
        ).scalar_one()
        assert provenance_col == "mastery_policy_provenance"
        class_count = conn.execute(
            text(
                "SELECT COUNT(*) FROM ontology_class c "
                "JOIN ontology_namespace n ON n.id = c.namespace_id "
                "WHERE n.key = :key"
            ),
            {"key": CORE_NAMESPACE_KEY},
        ).scalar_one()
        # Base core classes + Claim extension from d4e5f6a7b8c9.
        assert class_count == len(CORE_CLASSES) + 1

        namespace_id = conn.execute(
            text("SELECT id FROM ontology_namespace WHERE key = :key"),
            {"key": CORE_NAMESPACE_KEY},
        ).scalar_one()
        actor_id = conn.execute(text("SELECT id FROM actor WHERE name = 'system'")).scalar_one()
        assert namespace_id == stable_seed_id("namespace", CORE_NAMESPACE_KEY)
        assert actor_id == stable_seed_id("actor", "system")
    engine.dispose()


def test_seed_is_deterministic(db_session: Session) -> None:
    first = seed_core_ontology(db_session)
    second = seed_core_ontology(db_session)

    assert first["namespace"] == CORE_NAMESPACE_KEY
    assert second["created"] is False
    assert second["class_count"] == first["class_count"]
    assert second["predicate_count"] == first["predicate_count"]

    class_keys = set(
        db_session.execute(
            text(
                "SELECT c.key FROM ontology_class c "
                "JOIN ontology_namespace n ON n.id = c.namespace_id "
                "WHERE n.key = :key"
            ),
            {"key": CORE_NAMESPACE_KEY},
        ).scalars()
    )
    # Exact base core + Claim migration extension only (no arbitrary growth).
    assert class_keys == set(CORE_CLASSES) | {CLAIM_CLASS_KEY}
    assert first["class_count"] == len(class_keys)

    parent_links = set(
        db_session.execute(
            text(
                "SELECT child.key, parent.key "
                "FROM ontology_class_parent link "
                "JOIN ontology_class child ON child.id = link.child_class_id "
                "JOIN ontology_class parent ON parent.id = link.parent_class_id"
            )
        ).all()
    )
    assert parent_links == set(CORE_INHERITANCE) | {(CLAIM_CLASS_KEY, "Thing")}

    predicate_keys = set(
        db_session.execute(
            text(
                "SELECT p.key FROM ontology_predicate p "
                "JOIN ontology_namespace n ON n.id = p.namespace_id "
                "WHERE n.key = :key"
            ),
            {"key": CORE_NAMESPACE_KEY},
        ).scalars()
    )
    assert predicate_keys == {item[0] for item in CORE_PREDICATES} | set(
        CLAIM_BINDING_PREDICATE_KEYS
    )
    assert first["predicate_count"] == len(predicate_keys)


def test_bootstrap_installs_identity_graph_predicates(db_session: Session) -> None:
    first = bootstrap_system_ontology(db_session)
    ontology = OntologyRepository(db_session)
    for key in ("employedBy", "spouseOf", "parentOf"):
        row = ontology.get_predicate_by_key(namespace_key=CORE_NAMESPACE_KEY, predicate_key=key)
        assert row is not None, f"missing identity graph predicate {key}"
    assert first["identity_graph"]["created_predicates"] in {0, 3}
    second = bootstrap_system_ontology(db_session)
    assert second["identity_graph"]["created_predicates"] == 0


def test_bootstrap_installs_claim_ontology(db_session: Session) -> None:
    first = bootstrap_system_ontology(db_session)
    ontology = OntologyRepository(db_session)
    claim = ontology.get_class_by_key(namespace_key=CORE_NAMESPACE_KEY, class_key="Claim")
    assert claim is not None
    for key in (
        "makesClaim",
        "claimText",
        "claimSubject",
        "claimPredicateKey",
        "claimObject",
        "claimObjectString",
        "epistemicKind",
        "claimPolarity",
        "claimStatus",
        "claimDerivation",
        "aboutEntity",
    ):
        row = ontology.get_predicate_by_key(namespace_key=CORE_NAMESPACE_KEY, predicate_key=key)
        assert row is not None, f"missing claim predicate {key}"
    # Migration already seeded Claim; ensure is a no-op.
    assert first["claim"]["created_classes"] == 0
    assert first["claim"]["created_predicates"] == 0
    second = bootstrap_system_ontology(db_session)
    assert second["claim"]["created_classes"] == 0
    assert second["claim"]["created_predicates"] == 0
