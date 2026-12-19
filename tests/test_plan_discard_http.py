"""HTTP discard lifecycle for uncommitted execution plans."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from semantic_memory.config import get_settings
from semantic_memory.models.capabilities import DEFAULT_AGENT_CAPABILITIES


def _admin_headers() -> dict[str, str]:
    return {"X-Admin-Token": get_settings().admin_api_token}


def _ensure_writer_http(client: TestClient) -> None:
    response = client.post(
        "/v1/actors/ensure",
        headers=_admin_headers(),
        json={
            "key": "discard-writer",
            "actor_type": "agent",
            "capabilities": [cap.value for cap in DEFAULT_AGENT_CAPABILITIES],
            "status": "active",
        },
    )
    assert response.status_code == 200, response.text


def test_http_discard_preview_plan_preserves_audit_and_blocks_commit(
    client: TestClient,
) -> None:
    _ensure_writer_http(client)
    prepared = client.post(
        "/v1/execution-plans/prepare",
        json={
            "actor_key": "discard-writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "dry_run": True,
            "entities": [
                {
                    "client_item_id": "e1",
                    "canonical_name": f"Preview {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ],
        },
    )
    assert prepared.status_code == 200, prepared.text
    plan_id = prepared.json()["plan_id"]
    assert prepared.json()["status"] == "ready"

    denied = client.post(
        "/v1/execution-plans/commit",
        json={
            "actor_key": "discard-writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "plan_id": plan_id,
        },
    )
    assert denied.status_code == 422, denied.text
    assert denied.json()["error_code"] == "VALIDATION_FAILED"
    assert "cannot be committed" in denied.json()["message"]

    discarded = client.post(
        "/v1/execution-plans/discard",
        json={
            "actor_key": "discard-writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "plan_id": plan_id,
        },
    )
    assert discarded.status_code == 200, discarded.text
    assert discarded.json()["status"] == "discarded"
    assert discarded.json()["plan_id"] == plan_id

    got = client.get(f"/v1/execution-plans/{plan_id}")
    assert got.status_code == 200
    assert got.json()["status"] == "discarded"
    assert got.json()["plan_id"] == plan_id

    recommit = client.post(
        "/v1/execution-plans/commit",
        json={
            "actor_key": "discard-writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "plan_id": plan_id,
        },
    )
    assert recommit.status_code == 422, recommit.text
