"""Milestone J: assert_batch→prepare/commit bridge + HTTP operations surface."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from semantic_memory.config import get_settings
from semantic_memory.models import ActorType, Entity
from semantic_memory.models.capabilities import DEFAULT_AGENT_CAPABILITIES
from semantic_memory.models.enums import BatchStatus, CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.batches import AssertBatchRequest, BatchEntityItem, BatchStatementItem
from semantic_memory.schemas.execution_plans import (
    PlanEntityIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.batches import BatchService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.mutation_plan.batch_bridge import assert_batch_via_prepare_commit


def _ensure_actor(session: Session, key: str) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Token": get_settings().admin_api_token}


def _ensure_writer_http(client: TestClient, key: str = "ops-writer") -> None:
    response = client.post(
        "/v1/actors/ensure",
        headers=_admin_headers(),
        json={
            "key": key,
            "actor_type": "agent",
            "capabilities": [cap.value for cap in DEFAULT_AGENT_CAPABILITIES],
            "status": "active",
        },
    )
    assert response.status_code == 200


def test_batch_bridge_prepare_auto_commits(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    req = AssertBatchRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=str(uuid.uuid4()),
        entities=[
            BatchEntityItem(
                client_item_id="doc",
                canonical_name=f"Bridge Doc {uuid.uuid4().hex[:8]}",
                class_key="Document",
            )
        ],
        statements=[
            BatchStatementItem(
                client_item_id="desc",
                subject_client_item_id="doc",
                predicate_key="description",
                object_string="via prepare/commit bridge",
            )
        ],
    )
    view = assert_batch_via_prepare_commit(MutationPlanService(db_session), req)
    assert view.status == ExecutionPlanStatus.COMMITTED
    assert "doc" in view.client_id_map
    assert db_session.get(Entity, view.client_id_map["doc"]) is not None


def test_assert_batch_routes_through_prepare_commit(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    service = BatchService(db_session)
    response = service.assert_batch(
        AssertBatchRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                BatchEntityItem(
                    client_item_id="e1",
                    canonical_name=f"Routed Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert response.status == BatchStatus.SUCCEEDED
    assert response.retrieval.get("engine") == "prepare_commit"
    assert len(response.entity_ids) == 1


def test_http_prepare_commit_get_and_notifications(client: TestClient) -> None:
    _ensure_writer_http(client, "ops-writer")
    _ensure_writer_http(client, "ops-trim")
    prepare = client.post(
        "/v1/execution-plans/prepare",
        json={
            "actor_key": "ops-writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "commit_policy": "explicit",
            "recipient_actor_key": "ops-trim",
            "entities": [
                {
                    "client_item_id": "e1",
                    "canonical_name": f"HTTP Plan {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ],
        },
    )
    assert prepare.status_code == 200, prepare.text
    body = prepare.json()
    assert body["status"] == "ready"
    plan_id = body["plan_id"]

    got = client.get(f"/v1/execution-plans/{plan_id}")
    assert got.status_code == 200
    assert got.json()["status"] == "ready"

    committed = client.post(
        "/v1/execution-plans/commit",
        json={
            "actor_key": "ops-writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "plan_id": plan_id,
        },
    )
    assert committed.status_code == 200, committed.text
    assert committed.json()["status"] == "committed"

    notes = client.post(
        "/v1/notifications/list",
        json={"actor_key": "ops-trim", "unread_only": True, "limit": 20},
    )
    assert notes.status_code == 200, notes.text
    rows = notes.json()
    assert len(rows) >= 1
    note_id = rows[0]["notification_id"]

    denied = client.post(
        "/v1/notifications/list",
        json={
            "actor_key": "ops-writer",
            "recipient_actor_key": "ops-trim",
            "unread_only": True,
        },
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["error_code"] == "UNAUTHORIZED_OPERATION"

    ack = client.post(
        "/v1/notifications/acknowledge",
        json={
            "actor_key": "ops-trim",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "notification_ids": [note_id],
        },
    )
    assert ack.status_code == 200, ack.text
    assert ack.json()["acknowledged"] == 1


def test_pca_hierarchy_scale_prepare_commit(db_session: Session) -> None:
    """B1-style load: ~100 entities + ~199 relatedTo edges via prepare/commit."""
    _ensure_actor(db_session, "writer")
    suffix = uuid.uuid4().hex[:8]
    section_count = 6
    concept_count = 88
    entities = [
        PlanEntityIntent(
            client_item_id=f"sec-{i}",
            canonical_name=f"PCA Section {i} {suffix}",
            class_key="Document",
        )
        for i in range(section_count)
    ]
    entities.extend(
        PlanEntityIntent(
            client_item_id=f"concept-{i}",
            canonical_name=f"PCA Concept {i} {suffix}",
            class_key="Document",
        )
        for i in range(concept_count)
    )
    # ~199 unique hierarchy-like relatedTo edges (concepts → sections).
    statements = [
        PlanStatementIntent(
            client_item_id=f"rel-{i}",
            subject_client_item_id=f"concept-{i % concept_count}",
            predicate_key="relatedTo",
            object_client_item_id=f"sec-{(i // concept_count) % section_count}",
        )
        for i in range(199)
    ]
    service = MutationPlanService(db_session)
    view = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=entities,
            statements=statements,
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED
    assert len(view.client_id_map) == section_count + concept_count + 199
