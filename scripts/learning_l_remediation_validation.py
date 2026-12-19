#!/usr/bin/env python3
"""Milestone L remediation validation on a fresh production clone.

Uses durable LearningCatalogImporter (prepare/commit + batched Learning apply).
Does not touch production. Keeps any prior remediation clone untouched when
run against atlas_synapse_learning_remediation.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.db_safety import assert_not_production_database
from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.enums import ActorType
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning.catalog_import import LearningCatalogImporter
from semantic_memory.seeding.learning_ontology import ensure_learning_ontology

CLONE_DEFAULT = (
    "postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/"
    "atlas_synapse_learning_remediation"
)
PCA_CSV_DEFAULT = "/srv/satellite/apps/gcp-pca/src/data/source/gcp-pca-exam-style-corrected.csv"
CASE_STUDY = Path(__file__).resolve().parents[1] / "tests/fixtures/learning_case_study.json"


def _fingerprint(session: Session) -> dict:
    """Deterministic ULKM fingerprint for pre/post comparison."""
    entities = session.execute(
        text(
            """
            SELECT e.id::text, e.canonical_name, c.key AS class_key
            FROM entity e
            JOIN entity_type et ON et.entity_id = e.id
            JOIN ontology_class c ON c.id = et.class_id
            ORDER BY e.id
            """
        )
    ).mappings().all()
    statements = session.execute(
        text(
            """
            SELECT s.id::text, s.predicate_id::text, s.subject_entity_id::text,
                   coalesce(s.object_entity_id::text, ''),
                   coalesce(s.object_string, '')
            FROM statement s
            WHERE s.status = 'asserted'
            ORDER BY s.id
            """
        )
    ).all()
    ent_blob = "\n".join(f"{r['id']}|{r['canonical_name']}|{r['class_key']}" for r in entities)
    stmt_blob = "\n".join("|".join(str(x) for x in row) for row in statements)
    return {
        "entity_count": len(entities),
        "statement_count": len(statements),
        "entity_hash": hashlib.sha256(ent_blob.encode()).hexdigest(),
        "statement_hash": hashlib.sha256(stmt_blob.encode()).hexdigest(),
    }


def main() -> None:
    url = os.environ.get("DATABASE_URL", CLONE_DEFAULT)
    assert_not_production_database(url, context="L remediation validation")
    csv_path = Path(os.environ.get("PCA_CSV", PCA_CSV_DEFAULT))
    report_path = Path(
        os.environ.get(
            "REPORT_JSON",
            "docs/validation/milestone-l-remediation-report.json",
        )
    )
    case_study = json.loads(CASE_STUDY.read_text())
    # Case-study keys that exist after PCA classify (Availability + Elasticity + Kubernetes).
    case_study["knowledge_keys"] = [
        "label:availability",
        "label:elasticity",
        "tech:kubernetes",
    ]

    engine = create_engine(url, future=True)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, future=True)
    session = SessionLocal()
    report: dict = {
        "generated_at": datetime.now(UTC).isoformat(),
        "database": url.rsplit("/", 1)[-1],
        "production_touched": False,
        "milestone_l_closure": "OPEN",
        "recommendation": "NO-GO production",
    }
    try:
        ActorService(session).ensure(
            ActorEnsureRequest(key="learning-validate", actor_type=ActorType.AGENT)
        )
        session.commit()

        pre = _fingerprint(session)
        report["pre_import_fingerprint"] = pre

        onto = ensure_learning_ontology(session)
        session.commit()
        report["learning_ontology"] = onto

        importer = LearningCatalogImporter(session, entity_batch_size=40)
        t0 = time.perf_counter()
        first = importer.import_csv(
            csv_path,
            actor_key="learning-validate",
            catalog_id="gcp-pca",
            version="pca-v1",
            case_study=case_study,
        )
        session.commit()
        report["import"] = first.as_dict()
        report["import"]["wall_s"] = round(time.perf_counter() - t0, 3)

        # True idempotency
        t1 = time.perf_counter()
        second = importer.import_csv(
            csv_path,
            actor_key="learning-validate",
            catalog_id="gcp-pca",
            version="pca-v1",
            case_study=case_study,
        )
        session.commit()
        report["idempotent_reimport"] = {
            **second.as_dict(),
            "wall_s": round(time.perf_counter() - t1, 3),
            "same_scope": second.scope_id == first.scope_id,
        }

        # Conflict on changed content / same version
        rows = list(__import__("csv").DictReader(csv_path.open(encoding="utf-8-sig")))
        rows[0]["source_prompt"] = (rows[0].get("source_prompt") or "") + " __MUTATED__"
        conflict: dict = {"raised": False}
        try:
            importer.import_rows(
                rows,
                actor_key="learning-validate",
                catalog_id="gcp-pca",
                version="pca-v1",
                curriculum_name="GCP Professional Cloud Architect",
                certification_name="Google Cloud Professional Cloud Architect",
                case_study=case_study,
            )
        except ValidationFailedError as exc:
            conflict = {
                "raised": True,
                "message": str(exc),
                "details": getattr(exc, "details", {}),
            }
        report["immutable_version_conflict"] = conflict

        # New version reuses curriculum + knowledge
        v2 = importer.import_csv(
            csv_path,
            actor_key="learning-validate",
            catalog_id="gcp-pca",
            version="pca-v2",
            case_study=case_study,
        )
        session.commit()
        report["new_version"] = {
            **v2.as_dict(),
            "same_curriculum": v2.curriculum_entity_id == first.curriculum_entity_id,
            "distinct_scope": v2.scope_id != first.scope_id,
        }

        # Second curriculum sharing knowledge
        other = importer.import_csv(
            csv_path,
            actor_key="learning-validate",
            catalog_id="gcp-pca-shared",
            version="shared-v1",
            curriculum_name="PCA shared-knowledge twin",
            certification_name=None,
        )
        session.commit()
        report["shared_knowledge_curriculum"] = {
            **other.as_dict(),
            "distinct_curriculum": other.curriculum_entity_id != first.curriculum_entity_id,
        }

        post = _fingerprint(session)
        report["post_import_fingerprint"] = post
        report["fingerprint_delta"] = {
            "entity_delta": post["entity_count"] - pre["entity_count"],
            "statement_delta": post["statement_count"] - pre["statement_count"],
            "pre_entity_hash": pre["entity_hash"],
            "pre_statement_hash": pre["statement_hash"],
            "note": (
                "Pre-existing ULKM identity/content hashes captured before import; "
                "deltas are intended Learning catalog entities/statements only."
            ),
        }

        # Semantic quality probes
        class_counts = session.execute(
            text(
                """
                SELECT c.key, count(*) AS n
                FROM learning_scope_node n
                JOIN entity_type et ON et.entity_id = n.target_entity_id
                JOIN ontology_class c ON c.id = et.class_id
                WHERE n.scope_id = :scope AND n.node_type = 'target'
                GROUP BY c.key
                ORDER BY n DESC
                """
            ),
            {"scope": first.scope_id},
        ).mappings().all()
        doc_targets = session.execute(
            text(
                """
                SELECT count(*) FROM learning_scope_node n
                JOIN entity_type et ON et.entity_id = n.target_entity_id
                JOIN ontology_class c ON c.id = et.class_id
                WHERE n.scope_id = :scope AND n.node_type = 'target' AND c.key = 'Document'
                """
            ),
            {"scope": first.scope_id},
        ).scalar_one()
        covers = session.execute(
            text(
                """
                SELECT count(*) FROM statement s
                JOIN ontology_predicate p ON p.id = s.predicate_id
                WHERE p.key = 'coversKnowledge' AND s.status = 'active'
                  AND s.subject_entity_id = :curriculum
                """
            ),
            {"curriculum": first.curriculum_entity_id},
        ).scalar_one()
        report["semantic_audit"] = {
            "target_class_distribution": [dict(r) for r in class_counts],
            "document_placeholder_targets": int(doc_targets),
            "mechanical_covers_knowledge_from_curriculum": int(covers),
            "classification_samples": first.classification_samples,
            "unique_knowledge_vs_source_rows": {
                "source_rows": first.source_rows,
                "unique_knowledge_entities": first.unique_knowledge_entities,
                "assessment_records": first.assessment_records,
                "knowledge_label_records": first.knowledge_label_records,
            },
            "case_study_group_present": any(
                "Regional" in (r or "") or "Case study" in (r or "")
                for r in session.execute(
                    text(
                        "SELECT label FROM learning_scope_node WHERE scope_id = :s AND node_type = 'group'"
                    ),
                    {"s": first.scope_id},
                ).scalars()
            ),
        }

        report["merge_policy"] = {
            "history_preserving_merge": "DEFERRED_V1",
            "unsafe_merge_reject": "REQUIRED",
            "note": "Never silently discard or reassign assessment history.",
        }
        report["bw_n_gaps"] = [
            "B/W/N incomplete items remain Milestone M acceptance obligations — not waived.",
            "Shared test DB flake (test_proposals) remains an investigation item.",
        ]

        ok_idempotent = (
            second.outcome == "reused"
            and second.scope_id == first.scope_id
            and conflict.get("raised") is True
            and int(doc_targets) == 0
            and first.covers_knowledge_statements == 0
        )
        report["remediation_gate"] = {
            "durable_importer": True,
            "true_idempotency": second.outcome == "reused",
            "version_conflict": bool(conflict.get("raised")),
            "no_document_placeholders": int(doc_targets) == 0,
            "no_mechanical_covers_knowledge": first.covers_knowledge_statements == 0,
            "pass": ok_idempotent,
        }
        report["limitations"] = [
            "History-preserving LearningItem merge deferred from v1 (unsafe merges rejected).",
            "Assessment questions stored as source-revision provenance, not Claim entities (v1).",
            "B/W/N gaps remain visible for Milestone M.",
            "Validate against this fresh remediation clone; keep prior learning_clone for comparison.",
        ]
        if ok_idempotent:
            report["recommendation"] = (
                "Durable ingestion path demonstrated on fresh clone. "
                "Milestone L remains OPEN until Claim-level question provenance and "
                "B/W/N M obligations are accepted. NO-GO production."
            )
        else:
            report["recommendation"] = (
                "Remediation gate incomplete — keep L OPEN. NO-GO production."
            )
    finally:
        session.close()
        engine.dispose()

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(
        json.dumps(
            {
                "report": str(report_path),
                "closure": report["milestone_l_closure"],
                "gate_pass": report.get("remediation_gate", {}).get("pass"),
                "import_wall_s": report.get("import", {}).get("wall_s"),
                "unique_knowledge": report.get("import", {}).get("unique_knowledge_entities"),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
