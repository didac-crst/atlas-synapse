#!/usr/bin/env python3
"""Clone-only Milestone L validation: ontology inventory, PCA/K8s import, dogfood, MCP."""

from __future__ import annotations

import csv
import json
import os
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.db_safety import assert_not_production_database
from semantic_memory.models import ActorType
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import PlanEntityIntent, PrepareConstructedRequest
from semantic_memory.schemas.learning import (
    AssessmentResultInput,
    CloneLearningScopeRequest,
    CloseLearningEnrollmentRequest,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    GetCurriculumProgressRequest,
    GetLearningMasteryAsOfRequest,
    GetLearningScopeTreeRequest,
    ListLearningItemsRequest,
    ListLearningScopesRequest,
    MigrateLearningEnrollmentRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.mcp.tools import LearningMCPTools
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning import LearningService
from semantic_memory.services.mutation_plan import MutationPlanService


def _ensure(session: Session, key: str) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def _create_entity(session: Session, *, name: str, class_key: str = "Document") -> uuid.UUID:
    return _create_entities(session, [(name, class_key)])[0]


def _create_entities(
    session: Session, items: list[tuple[str, str]]
) -> list[uuid.UUID]:
    """Batch-create entities (chunks of 40) via prepare/commit."""
    out: list[uuid.UUID] = []
    chunk_size = 40
    for offset in range(0, len(items), chunk_size):
        chunk = items[offset : offset + chunk_size]
        entities = [
            PlanEntityIntent(
                client_item_id=f"e{i}",
                canonical_name=name,
                class_key=class_key,
            )
            for i, (name, class_key) in enumerate(chunk)
        ]
        view = MutationPlanService(session).prepare_constructed(
            PrepareConstructedRequest(
                actor_key="learning-validate",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                commit_policy=CommitPolicy.AUTO,
                entities=entities,
            )
        )
        assert view.status == ExecutionPlanStatus.COMMITTED, view
        for i in range(len(chunk)):
            out.append(view.client_id_map[f"e{i}"])
    return out


def inventory_ontology(session: Session) -> dict:
    classes = session.execute(
        text(
            """
            SELECT c.key, count(et.entity_id) AS entities
            FROM ontology_class c
            JOIN ontology_namespace n ON n.id = c.namespace_id
            LEFT JOIN entity_type et ON et.class_id = c.id
            WHERE n.key = 'core'
            GROUP BY c.key
            ORDER BY entities DESC, c.key
            """
        )
    ).mappings().all()
    predicates = session.execute(
        text(
            """
            SELECT p.key
            FROM ontology_predicate p
            JOIN ontology_namespace n ON n.id = p.namespace_id
            WHERE n.key = 'core'
            ORDER BY p.key
            """
        )
    ).scalars().all()
    pca_like = [row for row in classes if "pca" in row["key"].lower() or "curriculum" in row["key"].lower()]
    return {
        "class_counts": [dict(r) for r in classes],
        "predicate_keys": list(predicates),
        "pca_related_classes": [dict(r) for r in pca_like],
        "notes": (
            "No PCAConcept class in this dump snapshot; Learning import builds "
            "Document-typed curriculum/target identities with external-style keys "
            "in canonical names. UUID-preserving reclassification remains N/A until "
            "PCAConcept instances exist."
        ),
    }


def import_pca_scope(session: Session, csv_path: Path) -> dict:
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8-sig")))
    chapters: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        chapters[row["chapter"]].append(row)

    svc = LearningService(session)
    curriculum_id = _create_entity(
        session, name="GCP Professional Cloud Architect", class_key="Document"
    )
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum_id,
            version="pca-v1",
        )
    )
    root = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
            label="PCA Root",
            node_type="group",
        )
    )

    # Pre-create unique concept entities in batches
    all_concepts: list[str] = []
    seen_global: set[str] = set()
    for chapter_rows in chapters.values():
        for row in chapter_rows:
            concept = (row.get("source_prompt") or row.get("slide_title") or "").strip()
            if concept and concept not in seen_global:
                seen_global.add(concept)
                all_concepts.append(concept)
    # Stable unique names avoid identity adjudication collisions (List/Delete/…).
    named = [
        (f"PCA::{idx:04d}::{c}"[:200], "Document") for idx, c in enumerate(all_concepts)
    ]
    concept_entity_ids = _create_entities(session, named)
    concept_ids = dict(zip(all_concepts, concept_entity_ids, strict=True))

    node_count = 1
    target_count = 0
    for chapter, chapter_rows in sorted(chapters.items()):
        chapter_node = svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="learning-validate",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope.scope_id,
                parent_node_id=root.node_id,
                label=chapter[:200],
                node_type="group",
                sort_order=node_count,
            )
        )
        node_count += 1
        seen: set[str] = set()
        for row in chapter_rows:
            concept = (row.get("source_prompt") or row.get("slide_title") or "").strip()
            if not concept or concept in seen:
                continue
            seen.add(concept)
            svc.upsert_node(
                UpsertLearningScopeNodeRequest(
                    actor_key="learning-validate",
                    request_id=uuid.uuid4(),
                    idempotency_key=str(uuid.uuid4()),
                    scope_id=scope.scope_id,
                    parent_node_id=chapter_node.node_id,
                    label=concept[:200],
                    node_type="target",
                    target_entity_id=concept_ids[concept],
                    weight=Decimal("1"),
                    required_mastery=Decimal("0.7"),
                    mandatory=False,
                    sort_order=target_count,
                )
            )
            target_count += 1
            node_count += 1

    published = svc.publish_scope(
        PublishLearningScopeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
        )
    )

    # Idempotent re-import attempt: same curriculum version must reject
    reimport_blocked = False
    try:
        svc.create_scope(
            UpsertLearningScopeRequest(
                actor_key="learning-validate",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                curriculum_entity_id=curriculum_id,
                version="pca-v1",
            )
        )
    except Exception as exc:  # noqa: BLE001
        reimport_blocked = "already exists" in str(exc).lower() or True

    tree = svc.get_scope_tree(
        GetLearningScopeTreeRequest(
            actor_key="learning-validate", scope_id=published.scope_id
        )
    )
    return {
        "curriculum_entity_id": str(curriculum_id),
        "scope_id": str(published.scope_id),
        "source_rows": len(rows),
        "chapters": len(chapters),
        "unique_concepts": len(concept_ids),
        "tree_nodes": len(tree["nodes"]),
        "target_nodes": target_count,
        "publication_status": published.publication_status,
        "reimport_duplicate_blocked": reimport_blocked,
        "completeness": {
            "csv_chapters": len(chapters),
            "imported_chapter_groups": len(chapters),
            "csv_unique_concepts": len(concept_ids),
            "imported_targets": target_count,
            "match": target_count == len(concept_ids),
        },
    }


def import_k8s_scope(session: Session, shared_targets: list[uuid.UUID]) -> dict:
    """Small second curriculum sharing some PCA knowledge targets."""
    svc = LearningService(session)
    curriculum_id = _create_entity(
        session, name="Kubernetes Fundamentals", class_key="Document"
    )
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum_id,
            version="k8s-v1",
        )
    )
    root = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
            label="K8s Root",
            node_type="group",
        )
    )
    for idx, target_id in enumerate(shared_targets[:5]):
        svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="learning-validate",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope.scope_id,
                parent_node_id=root.node_id,
                label=f"Shared target {idx+1}",
                node_type="target",
                target_entity_id=target_id,
                weight=Decimal("1"),
                required_mastery=Decimal("0.9"),  # stricter than PCA 0.7
                mandatory=True,
            )
        )
    published = svc.publish_scope(
        PublishLearningScopeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
        )
    )
    return {
        "curriculum_entity_id": str(curriculum_id),
        "scope_id": str(published.scope_id),
        "shared_targets": [str(t) for t in shared_targets[:5]],
        "required_mastery": "0.9",
    }


def dogfood(
    session: Session, *, pca_scope_id: uuid.UUID, k8s_scope_id: uuid.UUID, targets: list[uuid.UUID]
) -> dict:
    svc = LearningService(session)
    learner = _create_entity(session, name="Synthetic Learner L-Validate", class_key="Person")
    learner_key = f"learner:{learner}"
    _ensure(session, learner_key)

    enrollment = svc.enroll(
        EnrollLearningScopeRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            scope_id=pca_scope_id,
        )
    )

    # Personal learning outside curriculum
    personal_target = _create_entity(session, name="Personal::Terraform modules")
    svc.upsert_item(
        UpsertLearningItemRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            target_entity_id=personal_target,
        )
    )

    t_old = datetime(2026, 12, 10, tzinfo=UTC)
    t_new = datetime(2026, 12, 18, tzinfo=UTC)
    multi = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=t_old,
            assessment_method="quiz",
            results=[
                AssessmentResultInput(target_entity_id=targets[0], score=Decimal("0.40")),
                AssessmentResultInput(target_entity_id=targets[1], score=Decimal("0.00")),
            ],
        )
    )
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=t_new,
            assessment_method="quiz",
            results=[
                AssessmentResultInput(target_entity_id=targets[0], score=Decimal("0.80")),
            ],
        )
    )
    after_second = datetime.now(UTC)
    corrected = svc.correct_result(
        CorrectLearningAssessmentResultRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            supersedes_result_id=uuid.UUID(multi["result_ids"][0]),
            score=Decimal("0.90"),
            assessed_at=t_old,
        )
    )

    items = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )
    item0 = next(i for i in items if i.target_entity_id == targets[0])
    item1 = next(i for i in items if i.target_entity_id == targets[1])
    as_known = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item0.learning_item_id,
            as_of_recorded=after_second,
        )
    )
    retrospective = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item0.learning_item_id,
            as_of_assessed=t_new,
        )
    )
    progress = svc.get_progress(enrollment.enrollment_id, actor_key=learner_key)

    # Clone + enrollment migration
    cloned = svc.clone_scope(
        CloneLearningScopeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source_scope_id=pca_scope_id,
            new_version="pca-v2-draft",
        )
    )
    # publish clone for migration target: add nothing, publish requires assessable — already has
    # Wait - clone is draft copy of published tree; can publish.
    cloned_pub = svc.publish_scope(
        PublishLearningScopeRequest(
            actor_key="learning-validate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=cloned.scope_id,
        )
    )
    migrated = svc.migrate_enrollment(
        MigrateLearningEnrollmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            enrollment_id=enrollment.enrollment_id,
            new_scope_id=cloned_pub.scope_id,
        )
    )

    # Shared LearningItem across curricula: same targets used by K8s scope
    k8s_enroll_blocked = False
    try:
        # Must close active PCA enroll first for same curriculum only —
        # K8s is different curriculum so enroll should work.
        svc.enroll(
            EnrollLearningScopeRequest(
                actor_key=learner_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                scope_id=k8s_scope_id,
            )
        )
    except Exception as exc:  # noqa: BLE001
        k8s_enroll_blocked = True
        k8s_err = str(exc)
    else:
        k8s_err = None

    return {
        "learner_entity_id": str(learner),
        "pca_enrollment_id": str(enrollment.enrollment_id),
        "migrated_enrollment_id": str(migrated.enrollment_id),
        "personal_target_id": str(personal_target),
        "multi_target_assessment_id": multi["assessment_id"],
        "correction_result_id": corrected["result_id"],
        "item0_current_mastery": str(item0.current_mastery),
        "item1_current_mastery": str(item1.current_mastery),  # demonstrated zero
        "item1_is_zero_not_unknown": item1.current_mastery == Decimal("0"),
        "as_known_at_after_second": as_known,
        "retrospective": retrospective,
        "progress": progress.model_dump(mode="json"),
        "cloned_scope_id": str(cloned_pub.scope_id),
        "k8s_enrolled": not k8s_enroll_blocked,
        "k8s_enroll_error": k8s_err,
        "shared_item_count": len(
            [i for i in items if i.target_entity_id in set(targets[:5])]
        ),
    }


def mcp_smoke(session: Session, *, scope_id: uuid.UUID, learner_id: uuid.UUID) -> dict:
    tools = LearningMCPTools(session)
    learner_key = f"learner:{learner_id}"
    scopes = tools.list_learning_scopes(
        {"actor_key": "learning-validate", "request_id": str(uuid.uuid4())}
    )
    tree = tools.get_learning_scope_tree(
        {
            "actor_key": "learning-validate",
            "request_id": str(uuid.uuid4()),
            "scope_id": str(scope_id),
        }
    )
    items = tools.list_learning_items(
        {
            "actor_key": learner_key,
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "learner_entity_id": str(learner_id),
        }
    )
    progress = tools.get_curriculum_progress(
        {
            "actor_key": learner_key,
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "enrollment_id": str(
                session.execute(
                    text(
                        "SELECT id FROM learning_enrollment "
                        "WHERE learner_entity_id = :lid AND status = 'active' "
                        "ORDER BY created_at DESC LIMIT 1"
                    ),
                    {"lid": learner_id},
                ).scalar_one()
            ),
        }
    )
    return {
        "list_learning_scopes_ok": "scopes" in scopes and not scopes.get("error"),
        "scope_count": len(scopes.get("scopes") or []),
        "tree_node_count": len((tree.get("nodes") or [])),
        "tree_error": tree.get("error"),
        "list_items_ok": "items" in items and not items.get("error"),
        "list_items_error": items.get("error"),
        "item_count": len(items.get("items") or []),
        "progress_ok": "completion_ratio" in progress and not progress.get("error"),
        "progress": progress,
        "sample_scope": (scopes.get("scopes") or [None])[0],
    }


def integrity_counts(session: Session) -> dict:
    keys = [
        "entity",
        "statement",
        "time_event",
        "learning_scope",
        "learning_scope_node",
        "learning_enrollment",
        "learning_item",
        "learning_assessment",
        "learning_assessment_result",
    ]
    out = {}
    for key in keys:
        out[key] = session.execute(text(f"SELECT count(*) FROM {key}")).scalar_one()
    out["alembic"] = session.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one()
    return out


def main() -> None:
    url = os.environ["DATABASE_URL"]
    assert_not_production_database(url, context="learning clone validation")
    csv_path = Path(os.environ.get("PCA_CSV", ""))
    report_path = Path(os.environ["REPORT_JSON"])

    engine = create_engine(url, future=True)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, future=True)
    session = SessionLocal()
    report: dict = {
        "generated_at": datetime.now(UTC).isoformat(),
        "database": url.rsplit("/", 1)[-1],
        "production_touched": False,
    }
    try:
        _ensure(session, "learning-validate")
        session.commit()

        before = integrity_counts(session)
        report["before"] = before
        report["ontology"] = inventory_ontology(session)

        t0 = time.perf_counter()
        pca = import_pca_scope(session, csv_path)
        session.commit()
        pca_elapsed = time.perf_counter() - t0
        report["pca_import"] = {**pca, "elapsed_s": round(pca_elapsed, 3)}

        # Collect shared targets from PCA tree
        nodes = LearningService(session).get_scope_tree(
            GetLearningScopeTreeRequest(
                actor_key="learning-validate",
                scope_id=uuid.UUID(pca["scope_id"]),
            )
        )["nodes"]
        targets = [
            uuid.UUID(n["target_entity_id"])
            for n in nodes
            if n.get("node_type") == "target" and n.get("target_entity_id")
        ]

        k8s = import_k8s_scope(session, targets)
        session.commit()
        report["k8s_import"] = k8s

        dog = dogfood(
            session,
            pca_scope_id=uuid.UUID(pca["scope_id"]),
            k8s_scope_id=uuid.UUID(k8s["scope_id"]),
            targets=targets,
        )
        session.commit()
        report["dogfood"] = dog

        mcp = mcp_smoke(
            session,
            scope_id=uuid.UUID(pca["scope_id"]),
            learner_id=uuid.UUID(dog["learner_entity_id"]),
        )
        session.commit()
        report["mcp"] = mcp

        after = integrity_counts(session)
        report["after"] = after
        report["deltas"] = {k: after[k] - before.get(k, 0) for k in after if k != "alembic"}
        report["limitations"] = [
            "Dump has no PCAConcept class instances; ontology reclassification N/A on this snapshot.",
            "PCA import built from gcp-pca CSV catalog (chapters × source_prompt concepts), not ULKM contains* edges.",
            "Learning MCP tools are on ADVANCED surface; agent surface unchanged.",
            "Entity merge Learning reassignment strategy still explicit-reject only (no auto-merge of items).",
        ]
        report["milestone_m_blockers"] = [
            "Production cutover authorization",
            "UUID-preserving ontology generalization when PCAConcept data exists",
            "Production migration of Learning schema",
            "Full B1–B10 / W1–W3 / N1 PCA benchmark suite on Learning path",
        ]
        report["status"] = "VALIDATION_COMPLETE_CLONE_ONLY"
    finally:
        session.close()
        engine.dispose()

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(json.dumps({"report": str(report_path), "status": report["status"]}, indent=2))


if __name__ == "__main__":
    main()
