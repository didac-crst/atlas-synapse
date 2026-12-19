"""Structured HTTP 422 responses for request-validation failures."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient


def _assert_structured_validation_error(response) -> dict:
    assert response.status_code == 422, response.text
    body = response.json()
    json.dumps(body)
    assert body["error_code"] == "VALIDATION_FAILED"
    assert body["message"] == "Request validation failed"
    assert body["retryable"] is False
    errors = body["details"]["errors"]
    assert isinstance(errors, list) and errors
    for item in errors:
        ctx = item.get("ctx") or {}
        for value in ctx.values():
            assert not isinstance(value, BaseException)
            json.dumps(value)
    return body


def test_time_event_offset_and_cursor_return_structured_422(client: TestClient) -> None:
    response = client.post(
        "/v1/time-events/list",
        json={
            "actor_key": "writer",
            "limit": 2,
            "offset": 1,
            "after_start_at": datetime(2026, 7, 1, tzinfo=UTC).isoformat(),
            "after_id": str(uuid.uuid4()),
        },
    )
    body = _assert_structured_validation_error(response)
    assert any("offset cannot be combined with a cursor" in str(item) for item in body["details"]["errors"])


def test_time_event_incomplete_cursor_returns_structured_422(client: TestClient) -> None:
    response = client.post(
        "/v1/time-events/list",
        json={
            "actor_key": "writer",
            "after_start_at": datetime(2026, 7, 1, tzinfo=UTC).isoformat(),
        },
    )
    _assert_structured_validation_error(response)


def test_empty_batch_returns_structured_422(client: TestClient) -> None:
    response = client.post(
        "/v1/batches/assert",
        json={
            "actor_key": "writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "entities": [],
            "statements": [],
        },
    )
    body = _assert_structured_validation_error(response)
    assert any(
        "at least one entity or statement item" in str(item)
        for item in body["details"]["errors"]
    )


def test_time_event_upsert_without_association_returns_structured_422(
    client: TestClient,
) -> None:
    response = client.post(
        "/v1/time-events/upsert",
        json={
            "actor_key": "writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "title": "Missing association",
            "precision": "day",
            "year": 2026,
            "month": 7,
            "day": 1,
        },
    )
    body = _assert_structured_validation_error(response)
    assert any(
        "at least one entity association" in str(item)
        for item in body["details"]["errors"]
    )


def test_observation_inverted_range_returns_structured_422(client: TestClient) -> None:
    later = datetime(2026, 7, 2, tzinfo=UTC)
    earlier = later - timedelta(days=1)
    response = client.post(
        "/v1/observations/query",
        json={
            "actor_key": "writer",
            "entity_id": str(uuid.uuid4()),
            "observed_from": later.isoformat(),
            "observed_to": earlier.isoformat(),
        },
    )
    body = _assert_structured_validation_error(response)
    assert any(
        "observed_from must be <= observed_to" in str(item)
        for item in body["details"]["errors"]
    )
