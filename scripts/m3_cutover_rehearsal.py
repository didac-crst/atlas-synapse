#!/usr/bin/env python3
"""Milestone M3 cutover rehearsal helpers — clone only, never production."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from semantic_memory.config import Settings
from semantic_memory.db_safety import assert_not_production_database
from semantic_memory.models import ActorType
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus, TimeEventPrecision
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    PlanEntityIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.learning import UpsertLearningScopeRequest
from semantic_memory.schemas.time_events import UpsertTimeEventRequest
from semantic_memory.seeding.learning_ontology import ensure_learning_ontology
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning.catalog_import import LearningCatalogImporter
from semantic_memory.services.learning.service import LearningService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.time_events import TimeEventService

ROOT = Path(__file__).resolve().parents[1]
BASELINE_COUNTS = {
    "entity": 1334,
    "statement": 6017,
    "ontology_class": 33,
    "ontology_predicate": 54,
    "source": 19,
    "statement_evidence": 6,
    "external_reference": 2,
    "actor": 5,
    "operation_log": 1313,
    "entity_alias": 1376,
}


def _session_factory(url: str):
    assert_not_production_database(url, context="m3 rehearsal")
    engine = create_engine(url, future=True)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def _counts(session) -> dict[str, int]:
    tables = {
        "entity": "entity",
        "statement": "statement",
        "ontology_class": "ontology_class",
        "ontology_predicate": "ontology_predicate",
        "source": "source",
        "statement_evidence": "statement_evidence",
        "external_reference": "external_reference",
        "actor": "actor",
        "operation_log": "operation_log",
        "entity_alias": "entity_alias",
        "source_content_revision": "source_content_revision",
        "execution_plan": "execution_plan",
        "notification": "notification",
        "time_event": "time_event",
        "learning_scope": "learning_scope",
    }
    out: dict[str, int] = {}
    for key, table in tables.items():
        try:
            out[key] = int(session.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())
        except Exception:
            session.rollback()
            out[key] = -1  # table absent at this migration level
    out["alembic"] = session.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    return out


def _content_manifest(session) -> dict[str, Any]:
    """Deterministic hashes over complete identity sets (not count-only)."""
    entity_rows = session.execute(
        text(
            "SELECT id::text, canonical_name, status::text, "
            "coalesce(merged_into_entity_id::text,''), created_at::text, updated_at::text "
            "FROM entity ORDER BY id"
        )
    ).all()
    stmt_rows = session.execute(
        text(
            "SELECT id::text, subject_entity_id::text, predicate_id::text, "
            "coalesce(object_entity_id::text,''), coalesce(object_string,''), "
            "coalesce(object_number::text,''), coalesce(object_boolean::text,''), "
            "coalesce(object_datetime::text,''), status::text, "
            "coalesce(superseded_by_statement_id::text,''), "
            "coalesce(retracts_statement_id::text,'') "
            "FROM statement ORDER BY id"
        )
    ).all()
    ext_rows = session.execute(
        text(
            "SELECT id::text, entity_id::text, source_system, external_id "
            "FROM external_reference ORDER BY id"
        )
    ).all()
    evid_rows = session.execute(
        text(
            "SELECT id::text, statement_id::text, source_id::text, "
            "coalesce(excerpt,''), coalesce(locator,'') "
            "FROM statement_evidence ORDER BY id"
        )
    ).all()
    class_rows = session.execute(
        text(
            "SELECT id::text, key, is_deprecated::text, "
            "coalesce(current_revision_id::text,'') FROM ontology_class ORDER BY key"
        )
    ).all()
    pred_rows = session.execute(
        text(
            "SELECT id::text, key, is_deprecated::text, "
            "coalesce(current_revision_id::text,'') FROM ontology_predicate ORDER BY key"
        )
    ).all()

    def digest(rows: list) -> str:
        payload = "\n".join("|".join(str(c) for c in row) for row in rows)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    return {
        "entity_count": len(entity_rows),
        "statement_count": len(stmt_rows),
        "external_reference_count": len(ext_rows),
        "statement_evidence_count": len(evid_rows),
        "ontology_class_count": len(class_rows),
        "ontology_predicate_count": len(pred_rows),
        "entity_sha256": digest(entity_rows),
        "statement_sha256": digest(stmt_rows),
        "external_reference_sha256": digest(ext_rows),
        "statement_evidence_sha256": digest(evid_rows),
        "ontology_class_sha256": digest(class_rows),
        "ontology_predicate_sha256": digest(pred_rows),
        "sample_entity_ids_head": [r[0] for r in entity_rows[:5]],
        "sample_entity_ids_tail": [r[0] for r in entity_rows[-5:]],
    }


def phase_pre_migrate(out_path: Path) -> None:
    url = os.environ["DATABASE_URL"]
    Session = _session_factory(url)
    with Session() as session:
        payload = {
            "phase": "pre-migrate",
            "recorded_at": datetime.now(UTC).isoformat(),
            "counts": _counts(session),
            "manifest": _content_manifest(session),
            "baseline_expected": BASELINE_COUNTS,
        }
        baseline_ok = all(
            payload["counts"].get(k) == v for k, v in BASELINE_COUNTS.items()
        )
        payload["baseline_match"] = baseline_ok
        if not baseline_ok:
            payload["baseline_diffs"] = {
                k: {"expected": v, "actual": payload["counts"].get(k)}
                for k, v in BASELINE_COUNTS.items()
                if payload["counts"].get(k) != v
            }
    out_path.write_text(json.dumps(payload, indent=2, default=str) + "\n")
    print(json.dumps({"pre_migrate_ok": baseline_ok, "alembic": payload["counts"]["alembic"]}))


def _ensure_actor(session, key: str) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def phase_rehearse() -> None:
    url = os.environ["DATABASE_URL"]
    pre_path = Path(os.environ["M3_PRE_JSON"])
    report_path = Path(os.environ["M3_REPORT_JSON"])
    pre = json.loads(pre_path.read_text())
    pca_csv = Path(os.environ.get("PCA_CSV", ""))
    container = os.environ["M3_CONTAINER"]
    clone_db = os.environ["M3_CLONE_DB"]
    rollback_dump = os.environ["M3_ROLLBACK_DUMP"]

    report: dict[str, Any] = {
        "gate": "M3",
        "recorded_at": datetime.now(UTC).isoformat(),
        "git_hint": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "production_baseline": {
            "backup": "/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z",
            "alembic": "f8a9b0c1d2e3",
            "app_image": "satellite-atlas-synapse:local",
            "app_image_sha256": "sha256:7bfbd794d69abcf1390c11056cd93151fd88374cf00cb3f4836797f2e44c0ce6",
            "live_prod_alembic_read_only": "f8a9b0c1d2e3",
            "live_prod_entities": 1334,
            "live_prod_statements": 6017,
        },
        "pre_migrate": pre,
        "checks": {},
        "production": "NOT_AUTHORIZED",
    }

    Session = _session_factory(url)
    with Session() as session:
        post_counts = _counts(session)
        post_manifest = _content_manifest(session)
        report["post_migrate"] = {"counts": post_counts, "manifest": post_manifest}

        # Pre-existing ULKM content must be byte-identical in identity sets.
        content_ok = (
            post_manifest["entity_sha256"] == pre["manifest"]["entity_sha256"]
            and post_manifest["statement_sha256"] == pre["manifest"]["statement_sha256"]
            and post_manifest["external_reference_sha256"]
            == pre["manifest"]["external_reference_sha256"]
            and post_manifest["statement_evidence_sha256"]
            == pre["manifest"]["statement_evidence_sha256"]
        )
        report["checks"]["preexisting_content_hashes"] = {
            "status": "PASS" if content_ok else "FAIL",
            "entity_match": post_manifest["entity_sha256"] == pre["manifest"]["entity_sha256"],
            "statement_match": post_manifest["statement_sha256"]
            == pre["manifest"]["statement_sha256"],
            "external_ref_match": post_manifest["external_reference_sha256"]
            == pre["manifest"]["external_reference_sha256"],
            "evidence_match": post_manifest["statement_evidence_sha256"]
            == pre["manifest"]["statement_evidence_sha256"],
        }
        if not content_ok:
            raise SystemExit("FAIL: pre-existing content hashes diverged after migrate")

        report["checks"]["migration_head"] = {
            "status": "PASS" if post_counts["alembic"] == "l1a2b3c4d5e6" else "FAIL",
            "alembic": post_counts["alembic"],
        }

        # Governed Learning ontology (clone only).
        ensure_learning_ontology(session)
        session.commit()
        after_onto = _content_manifest(session)
        report["checks"]["learning_ontology_governed"] = {
            "status": "PASS",
            "ontology_class_before": post_manifest["ontology_class_count"],
            "ontology_class_after": after_onto["ontology_class_count"],
            "ontology_predicate_before": post_manifest["ontology_predicate_count"],
            "ontology_predicate_after": after_onto["ontology_predicate_count"],
            "entity_sha_unchanged": after_onto["entity_sha256"]
            == post_manifest["entity_sha256"],
            "statement_sha_unchanged": after_onto["statement_sha256"]
            == post_manifest["statement_sha256"],
        }
        if not (
            after_onto["entity_sha256"] == post_manifest["entity_sha256"]
            and after_onto["statement_sha256"] == post_manifest["statement_sha256"]
        ):
            raise SystemExit("FAIL: ontology seeding mutated entity/statement content")

        _ensure_actor(session, "m3-writer")
        session.commit()

        # Mixed ULKM prepare/commit smoke (Person + Concept + Curriculum).
        suffix = uuid.uuid4().hex[:8]
        t0 = time.perf_counter()
        plan = MutationPlanService(session).prepare_constructed(
            PrepareConstructedRequest(
                actor_key="m3-writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                commit_policy=CommitPolicy.AUTO,
                entities=[
                    PlanEntityIntent(
                        client_item_id="person",
                        canonical_name=f"M3 Rehearsal Person {suffix}",
                        class_key="Person",
                    ),
                    PlanEntityIntent(
                        client_item_id="concept",
                        canonical_name=f"M3 Rehearsal Concept {suffix}",
                        class_key="Concept",
                    ),
                    PlanEntityIntent(
                        client_item_id="curr",
                        canonical_name=f"M3 Rehearsal Curriculum {suffix}",
                        class_key="Curriculum",
                    ),
                ],
                statements=[
                    PlanStatementIntent(
                        client_item_id="desc",
                        subject_client_item_id="concept",
                        predicate_key="description",
                        object_string="M3 cutover rehearsal concept",
                    )
                ],
            )
        )
        ulkm_elapsed = time.perf_counter() - t0
        report["checks"]["ulkm_prepare_commit_smoke"] = {
            "status": "PASS" if plan.status == ExecutionPlanStatus.COMMITTED else "FAIL",
            "plan_status": str(plan.status),
            "elapsed_s": round(ulkm_elapsed, 3),
        }
        if plan.status != ExecutionPlanStatus.COMMITTED:
            raise SystemExit("FAIL: ULKM prepare/commit smoke")

        concept_id = uuid.UUID(str(plan.client_id_map["concept"]))
        curr_id = uuid.UUID(str(plan.client_id_map["curr"]))
        te = TimeEventService(session).upsert(
            UpsertTimeEventRequest(
                actor_key="m3-writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                title="M3 rehearsal",
                precision=TimeEventPrecision.DAY,
                year=2026,
                month=12,
                day=18,
                entity_ids=[concept_id],
            )
        )
        session.commit()
        report["checks"]["time_event_smoke"] = {
            "status": "PASS",
            "time_event_id": str(te.time_event_id),
        }

        # Learning smoke: draft scope on Curriculum.
        learning = LearningService(session)
        scope = learning.create_scope(
            UpsertLearningScopeRequest(
                actor_key="m3-writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                curriculum_entity_id=curr_id,
                version=f"m3-{suffix}",
            )
        )
        session.commit()
        report["checks"]["learning_scope_smoke"] = {
            "status": "PASS",
            "scope_id": str(scope.scope_id),
        }

        # Durable PCA catalog import when CSV present.
        if pca_csv.is_file():
            importer = LearningCatalogImporter(session)
            t1 = time.perf_counter()
            result = importer.import_csv(
                pca_csv,
                actor_key="m3-writer",
                catalog_id=f"m3-pca-{uuid.uuid4().hex[:8]}",
                version="m3-v1",
                curriculum_name=f"M3 PCA {uuid.uuid4().hex[:6]}",
            )
            session.commit()
            report["checks"]["pca_catalog_import"] = {
                "status": "PASS" if result.outcome == "imported" else "FAIL",
                "outcome": result.outcome,
                "elapsed_s": round(time.perf_counter() - t1, 3),
                "unique_knowledge_entities": result.unique_knowledge_entities,
                "scope_id": str(result.scope_id) if result.scope_id else None,
            }
            if result.outcome != "imported":
                raise SystemExit(f"FAIL: PCA import outcome={result.outcome}")
        else:
            report["checks"]["pca_catalog_import"] = {
                "status": "SKIP",
                "reason": f"CSV missing: {pca_csv}",
            }

        # Capture post-smoke entity/statement hashes for rollback comparison target.
        smoke_manifest = _content_manifest(session)
        report["post_smoke_manifest"] = {
            "entity_count": smoke_manifest["entity_count"],
            "statement_count": smoke_manifest["statement_count"],
            "entity_sha256": smoke_manifest["entity_sha256"],
            "statement_sha256": smoke_manifest["statement_sha256"],
            "alembic": _counts(session)["alembic"],
        }

    # DB rollback drill: restore pre-migrate dump into a sibling DB and verify hashes.
    rollback_db = f"{clone_db}_rollback"
    subprocess.check_call(
        [
            "docker",
            "exec",
            container,
            "psql",
            "-U",
            "semantic_memory",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f"DROP DATABASE IF EXISTS {rollback_db} WITH (FORCE);",
        ]
    )
    subprocess.check_call(
        [
            "docker",
            "exec",
            container,
            "psql",
            "-U",
            "semantic_memory",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f"CREATE DATABASE {rollback_db} OWNER semantic_memory;",
        ]
    )
    subprocess.check_call(
        ["docker", "cp", rollback_dump, f"{container}:/tmp/m3_rollback_restore.dump"]
    )
    subprocess.check_call(
        [
            "docker",
            "exec",
            container,
            "pg_restore",
            "-U",
            "semantic_memory",
            "-d",
            rollback_db,
            "--no-owner",
            "--no-acl",
            "--role=semantic_memory",
            "--exit-on-error",
            "/tmp/m3_rollback_restore.dump",
        ]
    )
    rollback_url = url.rsplit("/", 1)[0] + f"/{rollback_db}"
    assert_not_production_database(rollback_url, context="m3 rollback drill")
    RSession = _session_factory(rollback_url)
    with RSession() as session:
        rb_manifest = _content_manifest(session)
        rb_counts = _counts(session)
        rb_ok = (
            rb_manifest["entity_sha256"] == pre["manifest"]["entity_sha256"]
            and rb_manifest["statement_sha256"] == pre["manifest"]["statement_sha256"]
            and rb_counts["alembic"] == pre["counts"]["alembic"]
        )
        report["checks"]["database_rollback_drill"] = {
            "status": "PASS" if rb_ok else "FAIL",
            "rollback_db": rollback_db,
            "alembic_restored": rb_counts["alembic"],
            "entity_hash_match": rb_manifest["entity_sha256"]
            == pre["manifest"]["entity_sha256"],
            "statement_hash_match": rb_manifest["statement_sha256"]
            == pre["manifest"]["statement_sha256"],
        }
        if not rb_ok:
            raise SystemExit("FAIL: database rollback drill hash mismatch")

    # Application rollback evidence: previous image artifact present in backup.
    image_tar = Path(
        "/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z/"
        "satellite-atlas-synapse-local-20261218T192431Z.tar.gz"
    )
    report["checks"]["application_rollback_artifact"] = {
        "status": "PASS" if image_tar.is_file() else "FAIL",
        "path": str(image_tar),
        "bytes": image_tar.stat().st_size if image_tar.is_file() else 0,
        "note": (
            "Rehearsal verifies artifact presence + documented reload procedure; "
            "does not restart production containers."
        ),
    }

    # Drop rollback sibling to avoid clutter (keep main M3 clone).
    subprocess.check_call(
        [
            "docker",
            "exec",
            container,
            "psql",
            "-U",
            "semantic_memory",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f"DROP DATABASE IF EXISTS {rollback_db} WITH (FORCE);",
        ]
    )
    subprocess.call(
        ["docker", "exec", container, "rm", "-f", "/tmp/m3_rollback_restore.dump"]
    )

    failures = [
        k
        for k, v in report["checks"].items()
        if isinstance(v, dict) and v.get("status") == "FAIL"
    ]
    report["gate_result"] = "PASS" if not failures else "FAIL"
    report["failures"] = failures
    report_path.write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(json.dumps({"gate_result": report["gate_result"], "failures": failures}))
    if failures:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["pre-migrate", "rehearse"], required=True)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    if args.phase == "pre-migrate":
        if args.out is None:
            raise SystemExit("--out required for pre-migrate")
        phase_pre_migrate(args.out)
    else:
        phase_rehearse()


if __name__ == "__main__":
    main()
