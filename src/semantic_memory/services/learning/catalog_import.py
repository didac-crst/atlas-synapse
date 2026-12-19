"""Durable Learning catalog import via ULKM prepare/commit + batched Learning apply.

Separates:
  - source record identity (CSV row / fixture record)
  - canonical ULKM entity identity (external_ref)
  - curriculum-specific scope node identity (learning_scope_node)

Does not treat ULKM as a foreign-key registry. Does not mechanically assert
coversKnowledge for Learning tree membership.
"""

from __future__ import annotations

import csv
import json
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.learning import LearningRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.provenance import ProvenanceRepository
from semantic_memory.schemas.entities import ExternalReferenceInput
from semantic_memory.schemas.execution_plans import (
    PlanAddEvidenceIntent,
    PlanEnsureSourceIntent,
    PlanEntityIntent,
    PlanIngestSourceContentIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.seeding.learning_ontology import ensure_learning_ontology
from semantic_memory.services.learning.catalog_classify import (
    SOURCE_SYSTEM,
    KnowledgeCandidate,
    SourceRecordView,
    catalog_content_hash,
    derive_knowledge_for_row,
    normalize_label,
    source_record_id,
)
from semantic_memory.services.learning.service import LearningService
from semantic_memory.services.mutation_plan import MutationPlanService


DEFAULT_ENTITY_BATCH = 40


@dataclass
class CatalogImportTimings:
    prepare_s: float = 0.0
    resolution_s: float = 0.0
    entity_commit_s: float = 0.0
    learning_commit_s: float = 0.0
    total_s: float = 0.0


@dataclass
class CatalogImportResult:
    outcome: str  # imported | reused | conflict
    catalog_id: str
    version: str
    content_hash: str
    curriculum_entity_id: uuid.UUID | None = None
    certification_entity_id: uuid.UUID | None = None
    scope_id: uuid.UUID | None = None
    source_id: uuid.UUID | None = None
    source_revision_id: uuid.UUID | None = None
    source_document_entity_id: uuid.UUID | None = None
    source_rows: int = 0
    unique_knowledge_entities: int = 0
    assessment_records: int = 0
    knowledge_label_records: int = 0
    target_nodes: int = 0
    group_nodes: int = 0
    class_distribution: dict[str, int] = field(default_factory=dict)
    classification_samples: list[dict[str, Any]] = field(default_factory=list)
    entity_reuse_count: int = 0
    entity_create_count: int = 0
    covers_knowledge_statements: int = 0
    timings: CatalogImportTimings = field(default_factory=CatalogImportTimings)
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "catalog_id": self.catalog_id,
            "version": self.version,
            "content_hash": self.content_hash,
            "curriculum_entity_id": (
                None if self.curriculum_entity_id is None else str(self.curriculum_entity_id)
            ),
            "certification_entity_id": (
                None
                if self.certification_entity_id is None
                else str(self.certification_entity_id)
            ),
            "scope_id": None if self.scope_id is None else str(self.scope_id),
            "source_id": None if self.source_id is None else str(self.source_id),
            "source_revision_id": (
                None if self.source_revision_id is None else str(self.source_revision_id)
            ),
            "source_document_entity_id": (
                None
                if self.source_document_entity_id is None
                else str(self.source_document_entity_id)
            ),
            "source_rows": self.source_rows,
            "unique_knowledge_entities": self.unique_knowledge_entities,
            "assessment_records": self.assessment_records,
            "knowledge_label_records": self.knowledge_label_records,
            "target_nodes": self.target_nodes,
            "group_nodes": self.group_nodes,
            "class_distribution": dict(self.class_distribution),
            "classification_samples": list(self.classification_samples),
            "entity_reuse_count": self.entity_reuse_count,
            "entity_create_count": self.entity_create_count,
            "covers_knowledge_statements": self.covers_knowledge_statements,
            "timings": {
                "prepare_s": round(self.timings.prepare_s, 3),
                "resolution_s": round(self.timings.resolution_s, 3),
                "entity_commit_s": round(self.timings.entity_commit_s, 3),
                "learning_commit_s": round(self.timings.learning_commit_s, 3),
                "total_s": round(self.timings.total_s, 3),
            },
            "details": dict(self.details),
        }


class LearningCatalogImporter:
    """Prepare/commit catalog → ULKM entities + one Learning tree apply."""

    def __init__(
        self,
        session: Session,
        *,
        entity_batch_size: int = DEFAULT_ENTITY_BATCH,
        allow_cross_source_name_link: bool = False,
    ) -> None:
        self._session = session
        self._entity_batch_size = entity_batch_size
        # B7: default OFF. Linking catalog external_refs onto unique name+class
        # matches can later look like source authority over independently created
        # entities. Opt-in only for explicit identity-reuse experiments (not overwrite).
        self._allow_cross_source_name_link = allow_cross_source_name_link
        self._plans = MutationPlanService(session)
        self._learning = LearningService(session)
        self._entities = EntityRepository(session)
        self._learning_repo = LearningRepository(session)
        self._ontology = OntologyRepository(session)
        self._provenance_repo = ProvenanceRepository(session)

    def import_csv(
        self,
        path: Path | str,
        *,
        actor_key: str,
        catalog_id: str = "gcp-pca",
        version: str = "pca-v1",
        curriculum_name: str = "GCP Professional Cloud Architect",
        certification_name: str | None = "Google Cloud Professional Cloud Architect",
        publish: bool = True,
        ensure_ontology: bool = True,
        required_mastery: Decimal = Decimal("0.7"),
        case_study: dict[str, Any] | None = None,
        commit_learning_tree: bool = True,
    ) -> CatalogImportResult:
        rows = list(csv.DictReader(Path(path).open(encoding="utf-8-sig")))
        return self.import_rows(
            rows,
            actor_key=actor_key,
            catalog_id=catalog_id,
            version=version,
            curriculum_name=curriculum_name,
            certification_name=certification_name,
            publish=publish,
            ensure_ontology=ensure_ontology,
            required_mastery=required_mastery,
            case_study=case_study,
            commit_learning_tree=commit_learning_tree,
        )

    def import_rows(
        self,
        rows: list[dict[str, str]],
        *,
        actor_key: str,
        catalog_id: str,
        version: str,
        curriculum_name: str,
        certification_name: str | None = None,
        publish: bool = True,
        ensure_ontology: bool = True,
        required_mastery: Decimal = Decimal("0.7"),
        case_study: dict[str, Any] | None = None,
        commit_learning_tree: bool = True,
    ) -> CatalogImportResult:
        t0 = time.perf_counter()
        timings = CatalogImportTimings()
        content_hash = catalog_content_hash(rows, catalog_id=catalog_id, version=version)
        if case_study is not None:
            # Fold case-study identity into hash so fixture changes conflict correctly.
            content_hash = catalog_content_hash(
                rows + [{"chapter": "__case__", "slide": "0", "slide_title": json.dumps(case_study, sort_keys=True), "source_prompt": "", "rewritten_question": "", "good_answer": ""}],
                catalog_id=catalog_id,
                version=version,
            )

        if ensure_ontology:
            ensure_learning_ontology(self._session)

        prepare_t0 = time.perf_counter()
        class_fallback = self._class_fallback_map()
        prepared = self._prepare_records(rows, catalog_id=catalog_id)
        prepared = self._apply_class_fallback(prepared, class_fallback)
        prepared = self._consolidate_knowledge(prepared)
        timings.prepare_s = time.perf_counter() - prepare_t0

        # Resolve curriculum early for idempotency check.
        resolution_t0 = time.perf_counter()
        curriculum_ext = f"curriculum:{catalog_id}"
        existing_curriculum = self._entities.find_by_external_reference(
            source_system=SOURCE_SYSTEM, external_id=curriculum_ext
        )
        if existing_curriculum is not None:
            existing_scope = self._learning_repo.get_scope_by_curriculum_version(
                existing_curriculum.id, version
            )
            if existing_scope is not None:
                stored_hash = None
                if existing_scope.source_id is not None:
                    rev = self._provenance_repo.latest_content_revision(
                        existing_scope.source_id
                    )
                    if rev is not None:
                        stored_hash = (rev.metadata_json or {}).get("catalog_content_hash")
                        if not stored_hash:
                            # Fallback: revision body embeds the hash
                            try:
                                body = json.loads(rev.canonical_content or "{}")
                                stored_hash = body.get("catalog_content_hash")
                            except json.JSONDecodeError:
                                stored_hash = None
                if stored_hash == content_hash:
                    timings.resolution_s = time.perf_counter() - resolution_t0
                    timings.total_s = time.perf_counter() - t0
                    nodes = self._learning_repo.list_nodes(existing_scope.id)
                    return CatalogImportResult(
                        outcome="reused",
                        catalog_id=catalog_id,
                        version=version,
                        content_hash=content_hash,
                        curriculum_entity_id=existing_curriculum.id,
                        scope_id=existing_scope.id,
                        source_id=existing_scope.source_id,
                        source_rows=len(rows),
                        unique_knowledge_entities=sum(
                            1 for n in nodes if n.node_type == "target"
                        ),
                        target_nodes=sum(1 for n in nodes if n.node_type == "target"),
                        group_nodes=sum(1 for n in nodes if n.node_type == "group"),
                        timings=timings,
                        details={"idempotent": True, "publication_status": existing_scope.publication_status},
                    )
                raise ValidationFailedError(
                    "Catalog version exists with different content hash",
                    details={
                        "catalog_id": catalog_id,
                        "version": version,
                        "scope_id": str(existing_scope.id),
                        "existing_hash": stored_hash,
                        "incoming_hash": content_hash,
                    },
                )

        # Build entity intents
        entities: list[PlanEntityIntent] = []
        statements: list[PlanStatementIntent] = []
        knowledge_by_key: dict[str, KnowledgeCandidate] = {}
        for cand in prepared["knowledge"].values():
            knowledge_by_key[cand.knowledge_key] = cand

        entities.append(
            PlanEntityIntent(
                client_item_id="curriculum",
                canonical_name=curriculum_name,
                class_key=class_fallback.get("Curriculum", "Curriculum"),
                external_reference=ExternalReferenceInput(
                    source_system=SOURCE_SYSTEM, external_id=curriculum_ext
                ),
            )
        )
        cert_client: str | None = None
        if certification_name:
            cert_client = "certification"
            cert_class = class_fallback.get("Certification", "Certification")
            entities.append(
                PlanEntityIntent(
                    client_item_id=cert_client,
                    canonical_name=certification_name,
                    class_key=cert_class,
                    external_reference=ExternalReferenceInput(
                        source_system=SOURCE_SYSTEM,
                        external_id=f"certification:{catalog_id}",
                    ),
                )
            )
            # Semantic edge justified independently of scope tree; only when
            # ontology endpoints match preparesFor domain/range.
            if (
                class_fallback.get("Curriculum") == "Curriculum"
                and cert_class == "Certification"
            ):
                statements.append(
                    PlanStatementIntent(
                        client_item_id="prep-for-cert",
                        subject_client_item_id="curriculum",
                        predicate_key="preparesFor",
                        object_client_item_id=cert_client,
                    )
                )

        entities.append(
            PlanEntityIntent(
                client_item_id="source-doc",
                canonical_name=f"{catalog_id} catalog source",
                class_key="Document",
                external_reference=ExternalReferenceInput(
                    source_system=SOURCE_SYSTEM,
                    external_id=f"source-document:{catalog_id}",
                ),
            )
        )

        class_dist: dict[str, int] = defaultdict(int)
        for cand in knowledge_by_key.values():
            class_dist[cand.class_key] += 1
            cid = f"k:{cand.knowledge_key}"
            entities.append(
                PlanEntityIntent(
                    client_item_id=cid,
                    canonical_name=cand.canonical_name[:200],
                    class_key=cand.class_key,
                    external_reference=ExternalReferenceInput(
                        source_system=SOURCE_SYSTEM, external_id=cand.external_id
                    ),
                )
            )
            if cand.description:
                statements.append(
                    PlanStatementIntent(
                        client_item_id=f"desc:{cand.knowledge_key}",
                        subject_client_item_id=cid,
                        predicate_key="description",
                        object_string=cand.description[:2000],
                    )
                )

        samples = self._classification_samples(prepared["records"], knowledge_by_key)
        timings.resolution_s = time.perf_counter() - resolution_t0

        # Commit entities (+ justified statements) in batches via prepare/commit.
        entity_t0 = time.perf_counter()
        client_id_map: dict[str, uuid.UUID] = {}
        create_count = 0
        reuse_count = 0

        # Partition: first batch includes curriculum/cert/doc + statements that
        # reference them; knowledge entities in subsequent batches; description
        # statements with their entities.
        anchor_ids = {"curriculum", "source-doc"}
        if cert_client:
            anchor_ids.add(cert_client)
        anchors = [e for e in entities if e.client_item_id in anchor_ids]
        knowledge_entities = [e for e in entities if e.client_item_id not in anchor_ids]
        anchor_statements = [
            s
            for s in statements
            if (s.subject_client_item_id in anchor_ids or s.object_client_item_id in anchor_ids)
            and not str(s.client_item_id).startswith("desc:")
        ]

        map1, c1, r1 = self._commit_entity_batch(
            actor_key=actor_key,
            entities=anchors,
            statements=anchor_statements,
            idempotency_key=f"{catalog_id}:{version}:anchors:{content_hash[:16]}",
        )
        client_id_map.update(map1)
        create_count += c1
        reuse_count += r1

        for batch_idx, start in enumerate(range(0, len(knowledge_entities), self._entity_batch_size)):
            chunk = knowledge_entities[start : start + self._entity_batch_size]
            chunk_ids = {e.client_item_id for e in chunk}
            chunk_stmts = [
                s
                for s in statements
                if s.subject_client_item_id in chunk_ids
                or s.object_client_item_id in chunk_ids
            ]
            m, c, r = self._commit_entity_batch(
                actor_key=actor_key,
                entities=chunk,
                statements=chunk_stmts,
                idempotency_key=f"{catalog_id}:{version}:k:{batch_idx}:{content_hash[:16]}",
            )
            client_id_map.update(m)
            create_count += c
            reuse_count += r

        timings.entity_commit_s = time.perf_counter() - entity_t0

        curriculum_id = client_id_map["curriculum"]
        source_doc_id = client_id_map["source-doc"]
        certification_id = client_id_map.get("certification")

        # Provenance via prepare/commit plan ops (ENSURE_SOURCE / INGEST / ADD_EVIDENCE).
        provenance_body = {
            "catalog_id": catalog_id,
            "version": version,
            "catalog_content_hash": content_hash,
            "records": [
                {
                    "source_record_id": rec.source_record_id,
                    "chapter": rec.chapter,
                    "slide": rec.slide,
                    "slide_title": rec.slide_title,
                    "source_prompt": rec.source_prompt,
                    "rewritten_question": rec.rewritten_question,
                    "material_kind": rec.material_kind,
                    "knowledge_key": rec.knowledge_key,
                    "knowledge_external_id": (
                        None
                        if rec.knowledge_key is None
                        else knowledge_by_key[rec.knowledge_key].external_id
                    ),
                    "knowledge_entity_id": (
                        None
                        if rec.knowledge_key is None
                        else str(client_id_map[f"k:{rec.knowledge_key}"])
                    ),
                }
                for rec in prepared["records"]
            ],
            "case_study": case_study,
        }
        evidence_intents: list[PlanAddEvidenceIntent] = []
        for stmt_client_id, statement_id in client_id_map.items():
            if not (
                stmt_client_id.startswith("desc:") or stmt_client_id == "prep-for-cert"
            ):
                continue
            evidence_intents.append(
                PlanAddEvidenceIntent(
                    client_item_id=f"ev:{stmt_client_id}",
                    statement_id=statement_id,
                    source_client_item_id="catalog-src",
                    excerpt=f"catalog:{catalog_id}:{version}",
                    locator=f"catalog/{catalog_id}/{version}/{stmt_client_id}",
                )
            )
        provenance_view = self._plans.prepare_constructed(
            PrepareConstructedRequest(
                actor_key=actor_key,
                request_id=uuid.uuid4(),
                idempotency_key=f"{catalog_id}:provenance:{content_hash}",
                commit_policy=CommitPolicy.AUTO,
                sources=[
                    PlanEnsureSourceIntent(
                        client_item_id="catalog-src",
                        source_system=SOURCE_SYSTEM,
                        external_id=f"source:{catalog_id}",
                        title=f"{catalog_id} learning catalog",
                        entity_id=source_doc_id,
                        content_hash=content_hash,
                        metadata={"catalog_id": catalog_id, "version": version},
                    )
                ],
                source_contents=[
                    PlanIngestSourceContentIntent(
                        client_item_id="catalog-rev",
                        source_client_item_id="catalog-src",
                        document_entity_id=source_doc_id,
                        content=json.dumps(
                            provenance_body, sort_keys=True, ensure_ascii=False
                        ),
                        content_format="text",
                        canonical_format="text",
                        metadata={
                            "catalog_id": catalog_id,
                            "version": version,
                            "catalog_content_hash": content_hash,
                            "record_count": len(prepared["records"]),
                        },
                    )
                ],
                evidence=evidence_intents,
            )
        )
        if provenance_view.status != ExecutionPlanStatus.COMMITTED:
            blockers = [b.model_dump(mode="json") for b in provenance_view.blockers]
            raise ValidationFailedError(
                provenance_view.error_message
                or "Catalog provenance plan did not commit",
                details={
                    "plan_id": str(provenance_view.plan_id),
                    "status": str(provenance_view.status),
                    "error_code": provenance_view.error_code,
                    "error_message": provenance_view.error_message,
                    "result": provenance_view.result,
                    "blockers": blockers,
                },
            )
        # client_id_map is immutable after READY; commit records actual ids in result.
        result = provenance_view.result or {}
        resolved = {
            str(k): uuid.UUID(str(v))
            for k, v in dict(result.get("resolved_client_ids") or {}).items()
        }
        source_id = resolved.get("catalog-src") or provenance_view.client_id_map["catalog-src"]
        revision_id = resolved.get("catalog-rev")
        if revision_id is None:
            latest = self._provenance_repo.latest_content_revision(source_id)
            if latest is None:
                raise ValidationFailedError(
                    "Catalog provenance commit missing content revision",
                    details={"source_id": str(source_id)},
                )
            revision_id = latest.id

        atomicity = {
            "ulkm_entity_batches": "separate prepare/commit changesets (idempotent via external_ref)",
            "source_revision": (
                "prepare/commit ENSURE_SOURCE + INGEST_SOURCE_CONTENT + ADD_EVIDENCE "
                "before Learning tree"
            ),
            "learning_tree_and_publish": (
                "single LEARNING_APPLY changeset (draft nodes + optional publish)"
            ),
            "whole_import_atomic": False,
            "curriculum_publication_atomic": True,
        }

        if not commit_learning_tree:
            timings.total_s = time.perf_counter() - t0
            assessment_n = sum(
                1 for r in prepared["records"] if r.material_kind == "assessment_question"
            )
            label_n = sum(
                1 for r in prepared["records"] if r.material_kind == "knowledge_label"
            )
            return CatalogImportResult(
                outcome="entities_committed",
                catalog_id=catalog_id,
                version=version,
                content_hash=content_hash,
                curriculum_entity_id=curriculum_id,
                certification_entity_id=certification_id,
                scope_id=None,
                source_id=source_id,
                source_revision_id=revision_id,
                source_document_entity_id=source_doc_id,
                source_rows=len(rows),
                unique_knowledge_entities=len(knowledge_by_key),
                assessment_records=assessment_n,
                knowledge_label_records=label_n,
                target_nodes=0,
                group_nodes=0,
                class_distribution=dict(class_dist),
                classification_samples=samples,
                entity_reuse_count=reuse_count,
                entity_create_count=create_count,
                covers_knowledge_statements=0,
                timings=timings,
                details={
                    "idempotent": False,
                    "publication_status": "none",
                    "no_mechanical_covers_knowledge": True,
                    "atomicity": atomicity,
                    "interrupted_before_learning_tree": True,
                },
            )

        # Build Learning tree actions (single atomic LEARNING_APPLY).
        learning_t0 = time.perf_counter()
        scope_id = uuid.uuid4()
        root_id = uuid.uuid4()
        actions: list[dict[str, Any]] = [
            {
                "type": "upsert_scope",
                "row": {
                    "id": str(scope_id),
                    "curriculum_entity_id": str(curriculum_id),
                    "version": version,
                    "publication_status": "draft",
                    "readiness_policy_version": "v1",
                    "curriculum_coverage": "partial",
                    "duplicate_weight_mode": "sum",
                    "source_id": str(source_id),
                },
            },
            {
                "type": "upsert_node",
                "row": {
                    "id": str(root_id),
                    "scope_id": str(scope_id),
                    "parent_node_id": None,
                    "target_entity_id": None,
                    "label": curriculum_name[:200],
                    "node_type": "group",
                    "sort_order": 0,
                    "weight": None,
                    "required_mastery": None,
                    "mandatory": False,
                    "required_assessment_level": None,
                },
            },
        ]

        chapters = prepared["chapters"]
        group_count = 1
        target_count = 0
        sort_chapter = 0
        # One target node per unique knowledge key (many source rows may share it).
        knowledge_to_chapters: dict[str, str] = {}
        for rec in prepared["records"]:
            if rec.knowledge_key and rec.knowledge_key not in knowledge_to_chapters:
                knowledge_to_chapters[rec.knowledge_key] = rec.chapter

        for chapter in sorted(chapters.keys()):
            sort_chapter += 1
            chapter_node_id = uuid.uuid4()
            actions.append(
                {
                    "type": "upsert_node",
                    "row": {
                        "id": str(chapter_node_id),
                        "scope_id": str(scope_id),
                        "parent_node_id": str(root_id),
                        "target_entity_id": None,
                        "label": chapter[:200],
                        "node_type": "group",
                        "sort_order": sort_chapter,
                        "weight": None,
                        "required_mastery": None,
                        "mandatory": False,
                        "required_assessment_level": None,
                    },
                }
            )
            group_count += 1
            chapter_keys = [
                key for key, ch in knowledge_to_chapters.items() if ch == chapter
            ]
            for sort_target, key in enumerate(sorted(chapter_keys)):
                cand = knowledge_by_key[key]
                entity_id = client_id_map[f"k:{key}"]
                actions.append(
                    {
                        "type": "upsert_node",
                        "row": {
                            "id": str(uuid.uuid4()),
                            "scope_id": str(scope_id),
                            "parent_node_id": str(chapter_node_id),
                            "target_entity_id": str(entity_id),
                            "label": cand.canonical_name[:200],
                            "node_type": "target",
                            "sort_order": sort_target,
                            "weight": str(Decimal("1")),
                            "required_mastery": str(required_mastery),
                            "mandatory": False,
                            "required_assessment_level": None,
                        },
                    }
                )
                target_count += 1

        # Optional case-study branch: group + shared targets (no new table).
        if case_study is not None:
            cs_group = uuid.uuid4()
            actions.append(
                {
                    "type": "upsert_node",
                    "row": {
                        "id": str(cs_group),
                        "scope_id": str(scope_id),
                        "parent_node_id": str(root_id),
                        "target_entity_id": None,
                        "label": str(case_study.get("label") or "Case study")[:200],
                        "node_type": "group",
                        "sort_order": sort_chapter + 1,
                        "weight": None,
                        "required_mastery": None,
                        "mandatory": False,
                        "required_assessment_level": None,
                    },
                }
            )
            group_count += 1
            for idx, key in enumerate(case_study.get("knowledge_keys") or []):
                if key not in knowledge_by_key:
                    continue
                actions.append(
                    {
                        "type": "upsert_node",
                        "row": {
                            "id": str(uuid.uuid4()),
                            "scope_id": str(scope_id),
                            "parent_node_id": str(cs_group),
                            "target_entity_id": str(client_id_map[f"k:{key}"]),
                            "label": knowledge_by_key[key].canonical_name[:200],
                            "node_type": "target",
                            "sort_order": idx,
                            "weight": str(Decimal("1")),
                            "required_mastery": str(required_mastery),
                            "mandatory": True,
                            "required_assessment_level": None,
                        },
                    }
                )
                target_count += 1

        if publish:
            actions.append(
                {
                    "type": "publish_scope",
                    "scope_id": str(scope_id),
                    "published_at": datetime.now(UTC).isoformat(),
                }
            )

        self._learning.commit_scope_tree(
            actor_key=actor_key,
            request_id=uuid.uuid4(),
            idempotency_key=f"{catalog_id}:{version}:tree:{content_hash}",
            actions=actions,
            curriculum_entity_id=curriculum_id,
            scope_id=scope_id,
            intent={
                "op": "import_learning_catalog",
                "catalog_id": catalog_id,
                "version": version,
                "content_hash": content_hash,
                "scope_id": str(scope_id),
            },
        )
        timings.learning_commit_s = time.perf_counter() - learning_t0
        timings.total_s = time.perf_counter() - t0

        assessment_n = sum(
            1 for r in prepared["records"] if r.material_kind == "assessment_question"
        )
        label_n = sum(1 for r in prepared["records"] if r.material_kind == "knowledge_label")

        return CatalogImportResult(
            outcome="imported",
            catalog_id=catalog_id,
            version=version,
            content_hash=content_hash,
            curriculum_entity_id=curriculum_id,
            certification_entity_id=certification_id,
            scope_id=scope_id,
            source_id=source_id,
            source_revision_id=revision_id,
            source_document_entity_id=source_doc_id,
            source_rows=len(rows),
            unique_knowledge_entities=len(knowledge_by_key),
            assessment_records=assessment_n,
            knowledge_label_records=label_n,
            target_nodes=target_count,
            group_nodes=group_count,
            class_distribution=dict(class_dist),
            classification_samples=samples,
            entity_reuse_count=reuse_count,
            entity_create_count=create_count,
            covers_knowledge_statements=0,
            timings=timings,
            details={
                "idempotent": False,
                "publication_status": "published" if publish else "draft",
                "no_mechanical_covers_knowledge": True,
                "atomicity": atomicity,
            },
        )

    def retrieve_catalog_records(
        self, *, source_id: uuid.UUID, revision_id: uuid.UUID | None = None
    ) -> dict[str, Any]:
        """Load SourceContentRevision record map (questions + knowledge mappings)."""
        revision = (
            self._provenance_repo.get_content_revision(revision_id)
            if revision_id is not None
            else self._provenance_repo.latest_content_revision(source_id)
        )
        if revision is None:
            raise ValidationFailedError(
                "Catalog source revision not found",
                details={"source_id": str(source_id), "revision_id": str(revision_id)},
            )
        try:
            body = json.loads(revision.canonical_content or "{}")
        except json.JSONDecodeError as exc:
            raise ValidationFailedError(
                "Catalog revision content is not valid JSON",
                details={"revision_id": str(revision.id)},
            ) from exc
        records = list(body.get("records") or [])
        return {
            "source_id": str(source_id),
            "revision_id": str(revision.id),
            "revision_number": revision.revision_number,
            "catalog_id": body.get("catalog_id"),
            "version": body.get("version"),
            "catalog_content_hash": body.get("catalog_content_hash")
            or (revision.metadata_json or {}).get("catalog_content_hash"),
            "record_count": len(records),
            "records": records,
        }

    def reconcile_catalog_records(self, *, source_id: uuid.UUID) -> dict[str, Any]:
        """Reconcile every source record: mapped / unmapped / ambiguous."""
        payload = self.retrieve_catalog_records(source_id=source_id)
        mapped: list[dict[str, Any]] = []
        unmapped: list[dict[str, Any]] = []
        ambiguous: list[dict[str, Any]] = []
        by_knowledge: dict[str, list[str]] = defaultdict(list)
        for rec in payload["records"]:
            kid = rec.get("knowledge_entity_id")
            key = rec.get("knowledge_key")
            locator = {
                "source_record_id": rec.get("source_record_id"),
                "material_kind": rec.get("material_kind"),
                "source_prompt": rec.get("source_prompt"),
                "rewritten_question": rec.get("rewritten_question"),
                "knowledge_key": key,
                "knowledge_entity_id": kid,
            }
            if not kid or not key:
                unmapped.append(locator)
                continue
            by_knowledge[str(kid)].append(str(rec.get("source_record_id")))
            # Ambiguous: assessment question mapped without a concrete prompt/question body
            if rec.get("material_kind") == "assessment_question" and not (
                rec.get("source_prompt") or rec.get("rewritten_question")
            ):
                ambiguous.append({**locator, "reason": "assessment_without_question_text"})
            else:
                mapped.append(locator)
        return {
            **{k: payload[k] for k in (
                "source_id",
                "revision_id",
                "revision_number",
                "catalog_id",
                "version",
                "catalog_content_hash",
                "record_count",
            )},
            "mapped_count": len(mapped),
            "unmapped_count": len(unmapped),
            "ambiguous_count": len(ambiguous),
            "unmapped": unmapped,
            "ambiguous": ambiguous,
            "knowledge_targets_with_multi_records": {
                k: v for k, v in by_knowledge.items() if len(v) > 1
            },
            "assessment_mapped": sum(
                1 for r in mapped if r.get("material_kind") == "assessment_question"
            ),
            "knowledge_label_mapped": sum(
                1 for r in mapped if r.get("material_kind") == "knowledge_label"
            ),
        }

    def _prepare_records(
        self, rows: list[dict[str, str]], *, catalog_id: str
    ) -> dict[str, Any]:
        records: list[SourceRecordView] = []
        knowledge: dict[str, KnowledgeCandidate] = {}
        chapters: dict[str, list[SourceRecordView]] = defaultdict(list)
        for idx, row in enumerate(rows):
            chapter = normalize_label(row.get("chapter", "") or "Unassigned")
            slide = normalize_label(row.get("slide", "") or str(idx))
            slide_title = normalize_label(row.get("slide_title", ""))
            prompt = normalize_label(row.get("source_prompt", ""))
            question = normalize_label(row.get("rewritten_question", ""))
            cand, kind = derive_knowledge_for_row(
                chapter=chapter,
                slide=slide,
                slide_title=slide_title,
                source_prompt=prompt,
            )
            key = None if cand is None else cand.knowledge_key
            if cand is not None and cand.knowledge_key not in knowledge:
                knowledge[cand.knowledge_key] = cand
            rec = SourceRecordView(
                source_record_id=source_record_id(
                    catalog_id=catalog_id, chapter=chapter, slide=slide, row_index=idx
                ),
                chapter=chapter,
                slide=slide,
                slide_title=slide_title,
                source_prompt=prompt,
                rewritten_question=question,
                row_index=idx,
                knowledge_key=key,
                material_kind=kind,
            )
            records.append(rec)
            chapters[chapter].append(rec)
        return {"records": records, "knowledge": knowledge, "chapters": chapters}

    def _apply_class_fallback(
        self, prepared: dict[str, Any], class_fallback: dict[str, str]
    ) -> dict[str, Any]:
        knowledge = {
            key: KnowledgeCandidate(
                knowledge_key=cand.knowledge_key,
                canonical_name=cand.canonical_name,
                class_key=class_fallback.get(cand.class_key, cand.class_key),
                external_id=cand.external_id,
                description=cand.description,
                reason=cand.reason,
            )
            for key, cand in prepared["knowledge"].items()
        }
        return {**prepared, "knowledge": knowledge}

    def _consolidate_knowledge(self, prepared: dict[str, Any]) -> dict[str, Any]:
        """Merge candidates that share (class, canonical_name) into one ULKM identity.

        Multiple slides/prompts can yield the same titled Concept; ULKM identity
        resolve is name+class scoped, so duplicate creates must not be planned.
        """
        knowledge: dict[str, KnowledgeCandidate] = dict(prepared["knowledge"])

        def _rank(key: str) -> int:
            if key.startswith("tech:"):
                return 0
            if key.startswith("label:"):
                return 1
            return 2

        by_identity: dict[tuple[str, str], list[str]] = defaultdict(list)
        for key, cand in knowledge.items():
            by_identity[(cand.class_key, cand.canonical_name.casefold())].append(key)

        alias_to_primary: dict[str, str] = {}
        consolidated: dict[str, KnowledgeCandidate] = {}
        for keys in by_identity.values():
            keys_sorted = sorted(keys, key=_rank)
            primary = keys_sorted[0]
            consolidated[primary] = knowledge[primary]
            for alias in keys_sorted:
                alias_to_primary[alias] = primary

        records: list[SourceRecordView] = []
        chapters: dict[str, list[SourceRecordView]] = defaultdict(list)
        for rec in prepared["records"]:
            new_key = None if rec.knowledge_key is None else alias_to_primary[rec.knowledge_key]
            updated = SourceRecordView(
                source_record_id=rec.source_record_id,
                chapter=rec.chapter,
                slide=rec.slide,
                slide_title=rec.slide_title,
                source_prompt=rec.source_prompt,
                rewritten_question=rec.rewritten_question,
                row_index=rec.row_index,
                knowledge_key=new_key,
                material_kind=rec.material_kind,
            )
            records.append(updated)
            chapters[updated.chapter].append(updated)
        return {"records": records, "knowledge": consolidated, "chapters": chapters}

    def _class_fallback_map(self) -> dict[str, str]:
        """Map desired class → available class (Technology→Concept if missing)."""
        desired = ("Technology", "Concept", "Curriculum", "LearningObjective", "Certification", "Skill")
        present = {
            key
            for key in desired
            if self._ontology.get_class_by_key(namespace_key="core", class_key=key) is not None
        }
        fallback: dict[str, str] = {}
        for key in desired:
            if key in present:
                fallback[key] = key
            elif key == "Technology" and "Concept" in present:
                fallback[key] = "Concept"
            elif "Concept" in present:
                fallback[key] = "Concept"
            else:
                fallback[key] = "Document"
        return fallback

    def _link_unique_name_matches(self, entities: list[PlanEntityIntent]) -> int:
        """Attach catalog external_refs to unique name+class matches before prepare.

        Identity resolve treats exact canonical-name matches as SUPPORTING only.
        Without a decisive external_ref/alias hit, an existing entity from another
        source namespace yields AMBIGUOUS rather than REUSE. Linking the catalog
        external_ref onto the unique match enables decisive cross-source reuse
        without changing the global identity policy.

        Disabled by default (B7): matching / linking must not imply overwrite
        authority over independently asserted knowledge.
        """
        if not self._allow_cross_source_name_link:
            return 0
        linked = 0
        for item in entities:
            ext = item.external_reference
            if ext is None:
                continue
            if (
                self._entities.find_by_external_reference(
                    source_system=ext.source_system, external_id=ext.external_id
                )
                is not None
            ):
                continue
            ontology_class = self._ontology.get_class_by_key(
                namespace_key=item.namespace_key, class_key=item.class_key
            )
            if ontology_class is None:
                continue
            matches = self._entities.find_by_canonical_name(
                item.canonical_name, class_id=ontology_class.id
            )
            if len(matches) != 1:
                continue
            self._entities.add_external_reference(
                entity_id=matches[0].id,
                source_system=ext.source_system,
                external_id=ext.external_id,
                uri=ext.uri,
                label=ext.label,
            )
            linked += 1
        if linked:
            self._session.flush()
        return linked

    def _commit_entity_batch(
        self,
        *,
        actor_key: str,
        entities: list[PlanEntityIntent],
        statements: list[PlanStatementIntent],
        idempotency_key: str,
    ) -> tuple[dict[str, uuid.UUID], int, int]:
        if not entities and not statements:
            return {}, 0, 0
        # Drop statements whose predicate is unknown (e.g. preparesFor not yet present).
        safe_statements: list[PlanStatementIntent] = []
        for stmt in statements:
            pred = self._ontology.get_predicate_by_key(
                namespace_key="core", predicate_key=stmt.predicate_key
            )
            if pred is None:
                continue
            safe_statements.append(stmt)

        self._link_unique_name_matches(entities)

        before_ids = {
            e.client_item_id: self._entities.find_by_external_reference(
                source_system=e.external_reference.source_system,
                external_id=e.external_reference.external_id,
            )
            for e in entities
            if e.external_reference is not None
        }
        view = self._plans.prepare_constructed(
            PrepareConstructedRequest(
                actor_key=actor_key,
                request_id=uuid.uuid4(),
                idempotency_key=idempotency_key,
                commit_policy=CommitPolicy.AUTO,
                entities=entities,
                statements=safe_statements,
            )
        )
        if view.status != ExecutionPlanStatus.COMMITTED:
            raise ValidationFailedError(
                view.error_message or "Catalog entity batch did not commit",
                details={
                    "plan_id": str(view.plan_id),
                    "status": str(view.status),
                    "error_code": view.error_code,
                    "error_message": view.error_message,
                    "blockers": [b.model_dump(mode="json") for b in view.blockers],
                    "result": view.result,
                },
            )
        # Prefer commit-resolved ids (assert/entity reuse may differ from prepare map).
        resolved = dict(view.client_id_map)
        for cid, raw in dict((view.result or {}).get("resolved_client_ids") or {}).items():
            resolved[cid] = uuid.UUID(str(raw))
        creates = 0
        reuses = 0
        for cid, entity_id in resolved.items():
            prior = before_ids.get(cid)
            if prior is not None and prior.id == entity_id:
                reuses += 1
            else:
                # REUSE via name resolution also counts as reuse when ext ref absent pre-commit
                if prior is not None:
                    reuses += 1
                else:
                    creates += 1
        return resolved, creates, reuses

    def _classification_samples(
        self,
        records: list[SourceRecordView],
        knowledge: dict[str, KnowledgeCandidate],
    ) -> list[dict[str, Any]]:
        wanted = [
            ("Elasticity", "Concept"),
            ("Kubernetes", "Technology"),
            ("Google Cloud Run", "Technology"),
        ]
        samples: list[dict[str, Any]] = []
        for name, expect in wanted:
            for cand in knowledge.values():
                if cand.canonical_name.lower() == name.lower():
                    samples.append(
                        {
                            "canonical_name": cand.canonical_name,
                            "class_key": cand.class_key,
                            "expected_class_family": expect,
                            "knowledge_key": cand.knowledge_key,
                            "reason": cand.reason,
                        }
                    )
                    break
        # One assessment-question sample
        for rec in records:
            if rec.material_kind == "assessment_question" and rec.knowledge_key:
                cand = knowledge[rec.knowledge_key]
                samples.append(
                    {
                        "source_record_id": rec.source_record_id,
                        "material_kind": rec.material_kind,
                        "source_prompt_excerpt": rec.source_prompt[:120],
                        "mapped_knowledge": cand.canonical_name,
                        "mapped_class": cand.class_key,
                        "note": "Assessment question is source material, not a ULKM entity",
                    }
                )
                break
        # One clean knowledge_label sample
        for rec in records:
            if rec.material_kind == "knowledge_label" and rec.knowledge_key:
                cand = knowledge[rec.knowledge_key]
                samples.append(
                    {
                        "source_record_id": rec.source_record_id,
                        "material_kind": rec.material_kind,
                        "canonical_name": cand.canonical_name,
                        "class_key": cand.class_key,
                        "reason": cand.reason,
                    }
                )
                break
        return samples
