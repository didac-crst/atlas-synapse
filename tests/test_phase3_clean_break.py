"""Phase 3 clean-break: HTTP write gate and worker actor authorization."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from semantic_memory.api.app import create_app
from semantic_memory.config import Settings
from semantic_memory.models import ActorType, Entity
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import (
    ActorStatus,
    CommitPolicy,
    ExecutionMode,
    ExecutionPlanStatus,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.repositories.actors import ActorRepository
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    PlanEntityIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.mutation_worker import MutationWorker


def _ensure_actor(session: Session, key: str) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def test_option_b_http_rejects_governed_legacy_writes(client: TestClient) -> None:
    app = create_app(Settings(http_write_surface="option_b"))
    app.dependency_overrides = client.app.dependency_overrides
    with TestClient(app) as gated:
        denied = gated.post(
            "/v1/statements",
            json={
                "actor_key": "writer",
                "request_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
                "subject_entity_id": str(uuid.uuid4()),
                "predicate_key": "description",
                "object_string": "nope",
            },
        )
        assert denied.status_code == 409
        body = denied.json()
        assert body["error_code"] == "LEGACY_WRITE_DISABLED"
        prepare = gated.post(
            "/v1/execution-plans/prepare",
            json={
                "actor_key": "writer",
                "request_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
                "commit_policy": "explicit",
                "entities": [
                    {
                        "client_item_id": "e1",
                        "canonical_name": f"Gate Doc {uuid.uuid4().hex[:6]}",
                        "class_key": "Document",
                    }
                ],
            },
        )
        # Actor may be missing in this isolated client; the route itself must
        # remain reachable (not 409 LEGACY_WRITE_DISABLED).
        assert prepare.status_code != 409 or prepare.json().get("error_code") != (
            "LEGACY_WRITE_DISABLED"
        )
        source_read = gated.get("/v1/ontology/classes", params={"class_key": "Person"})
        assert source_read.status_code == 200


def test_legacy_http_write_surface_keeps_statement_route() -> None:
    app = create_app(Settings(http_write_surface="legacy"))
    with TestClient(app) as legacy:
        denied_shape = legacy.post("/v1/statements", json={})
        assert denied_shape.status_code == 422


def test_async_worker_executes_as_initiating_actor(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    service = MutationPlanService(db_session)
    accepted = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            execution_mode=ExecutionMode.ASYNC,
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Worker Actor {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert accepted.status == ExecutionPlanStatus.ACCEPTED
    plan = db_session.get(ExecutionPlan, accepted.plan_id)
    assert plan is not None
    initiating_actor_id = plan.actor_id

    worker = MutationWorker(db_session, worker_id="phase3-worker")
    processed = worker.run_once()
    assert processed == [accepted.plan_id]

    committed = service.get_plan(accepted.plan_id)
    assert committed.status == ExecutionPlanStatus.COMMITTED
    entity_id = uuid.UUID(committed.result["created_entity_ids"][0])
    entity = db_session.get(Entity, entity_id)
    assert entity is not None
    assert entity.created_by_actor_id == initiating_actor_id
    refreshed = db_session.get(ExecutionPlan, accepted.plan_id)
    assert refreshed is not None
    assert refreshed.actor_id == initiating_actor_id


def test_async_worker_does_not_bypass_revoked_initiator_authorization(
    db_session: Session,
) -> None:
    ActorRepository(db_session).create(
        key="async-writer",
        actor_type=ActorType.AGENT,
        status=ActorStatus.ACTIVE,
        capabilities=[
            Capability.KNOWLEDGE_READ.value,
            Capability.KNOWLEDGE_WRITE.value,
        ],
    )
    service = MutationPlanService(db_session)
    accepted = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="async-writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            execution_mode=ExecutionMode.ASYNC,
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Revoked Worker {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    actor = ActorService(db_session).require_active_actor("async-writer")
    actor.capabilities = [Capability.KNOWLEDGE_READ.value]
    flag_modified(actor, "capabilities")
    db_session.flush()

    worker = MutationWorker(db_session, worker_id="phase3-worker-revoke")
    worker.run_once()
    plan = service.get_plan(accepted.plan_id)
    assert plan.status in {ExecutionPlanStatus.FAILED, ExecutionPlanStatus.BLOCKED}
    assert plan.error_code in {
        "UNAUTHORIZED_OPERATION",
        "UNAUTHORIZED",
        None,
    } or any(
        (blocker.error_code or "").startswith("UNAUTHORIZED")
        or "authorization" in (blocker.message or "").lower()
        or blocker.error_code == "UNAUTHORIZED_OPERATION"
        for blocker in plan.blockers
    )
    if plan.status == ExecutionPlanStatus.FAILED:
        assert "UNAUTH" in (plan.error_code or "") or "authorization" in (
            plan.error_message or ""
        ).lower() or plan.error_code == "UNAUTHORIZED_OPERATION"
    assert plan.status != ExecutionPlanStatus.COMMITTED
    assert not plan.result.get("created_entity_ids")


def test_require_non_production_database_refuses_production_name() -> None:
    settings = Settings(
        database_url=(
            "postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/atlas_synapse"
        ),
        require_non_production_database=True,
    )
    with pytest.raises(Exception, match="production"):
        settings.validate_runtime_guards()
