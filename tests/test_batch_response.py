"""assert_batch response projection and MCP size-budget guards."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.models import ActorType, Entity, Statement
from semantic_memory.models.enums import BatchStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.batches import (
    AssertBatchRequest,
    AssertBatchResponse,
    BatchEntityItem,
    BatchItemOutcome,
    BatchItemResult,
    BatchResponseMode,
    BatchStatementItem,
)
from semantic_memory.schemas.dry_run import OperationMode
from semantic_memory.schemas.entities import CreateEntityResponse, EntityResponse
from semantic_memory.schemas.statements import AssertStatementResponse, StatementResponse
from semantic_memory.services.actors import ActorService
from semantic_memory.services.batch_response import (
    DEFAULT_RESPONSE_BUDGET_BYTES,
    apply_response_mode,
    mcp_wire_bytes,
    project_compact,
    summarize,
)
from semantic_memory.services.batches import BatchService


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT))


def _fake_entity_item(client_item_id: str, name: str) -> BatchItemResult:
    eid = uuid.uuid4()
    now = datetime.now(UTC)
    entity = EntityResponse(
        id=eid,
        canonical_name=name,
        status="active",
        created_at=now,
        updated_at=now,
    )
    return BatchItemResult(
        client_item_id=client_item_id,
        outcome=BatchItemOutcome.CREATED,
        entity=CreateEntityResponse(
            outcome="CREATE",
            entity=entity,
            request_id=uuid.uuid4(),
        ),
    )


def _fake_statement_item(client_item_id: str, subject_id: uuid.UUID) -> BatchItemResult:
    sid = uuid.uuid4()
    now = datetime.now(UTC)
    stmt = StatementResponse(
        id=sid,
        subject_entity_id=subject_id,
        predicate_id=uuid.uuid4(),
        predicate_key="description",
        namespace_key="core",
        object_string="x" * 200,
        status="asserted",
        asserted_at=now,
        actor_id=uuid.uuid4(),
        created_at=now,
    )
    return BatchItemResult(
        client_item_id=client_item_id,
        outcome=BatchItemOutcome.CREATED,
        statement=AssertStatementResponse(
            outcome="CREATE",
            statement=stmt,
            request_id=uuid.uuid4(),
            conflict_ids=[],
        ),
        statement_ref=stmt,
    )


def _synthetic_full_response(n_entities: int, n_statements: int) -> AssertBatchResponse:
    created: list[BatchItemResult] = []
    entity_ids: list[uuid.UUID] = []
    for i in range(n_entities):
        item = _fake_entity_item(f"e-{i}", f"Synthetic Doc {i}")
        assert item.entity is not None and item.entity.entity is not None
        entity_ids.append(item.entity.entity.id)
        created.append(item)
    for i in range(n_statements):
        created.append(_fake_statement_item(f"s-{i}", entity_ids[i % len(entity_ids)]))
    return AssertBatchResponse(
        batch_id=uuid.uuid4(),
        status=BatchStatus.SUCCEEDED,
        created=created,
        request_id=uuid.uuid4(),
        dry_run=False,
        operation_mode=OperationMode.EXECUTE,
        would_persist=True,
        response_mode=BatchResponseMode.FULL,
    )


def test_compact_projection_strips_success_bodies_keeps_maps() -> None:
    full = _synthetic_full_response(3, 5)
    compact = project_compact(full)
    assert compact.response_mode == BatchResponseMode.COMPACT
    assert compact.created == []
    assert compact.reused == []
    assert compact.summary is not None
    assert compact.summary.entities_created == 3
    assert compact.summary.statements_created == 5
    assert len(compact.entity_ids) == 3
    assert len(compact.statement_ids) == 5
    assert compact.status == BatchStatus.SUCCEEDED


def test_1184_compact_under_default_budget() -> None:
    """Regression floor for the Cognagora V3 incident size class."""
    full = _synthetic_full_response(150, 1034)
    assert summarize(full).item_count == 1184
    full_wire = mcp_wire_bytes(full.model_dump(mode="json"))
    compact = apply_response_mode(
        full,
        requested_mode=BatchResponseMode.COMPACT,
        budget_bytes=DEFAULT_RESPONSE_BUDGET_BYTES,
    )
    assert compact.response_mode == BatchResponseMode.COMPACT
    assert compact.status == BatchStatus.SUCCEEDED
    assert compact.summary is not None
    assert compact.summary.item_count == 1184
    assert len(compact.entity_ids) == 150
    assert len(compact.statement_ids) == 1034
    assert compact.response_bytes is not None
    assert compact.response_bytes <= DEFAULT_RESPONSE_BUDGET_BYTES
    # Full dual-encoded payload for this shape should be far above compact.
    assert full_wire > compact.response_bytes


def test_full_over_budget_auto_downgrades_without_failing() -> None:
    full = _synthetic_full_response(20, 80)
    result = apply_response_mode(
        full,
        requested_mode=BatchResponseMode.FULL,
        budget_bytes=50_000,
    )
    assert result.status == BatchStatus.SUCCEEDED
    assert result.response_mode == BatchResponseMode.COMPACT
    assert result.response_truncated is True
    assert result.retrieval.get("auto_downgraded_from") == "full"
    assert result.created == []
    assert result.summary is not None


def test_assert_batch_default_compact(db_session: Session) -> None:
    _ensure_writer(db_session)
    result = BatchService(db_session).assert_batch(
        AssertBatchRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                BatchEntityItem(
                    client_item_id="doc-1",
                    canonical_name="Compact Default Doc",
                    class_key="Document",
                )
            ],
            statements=[
                BatchStatementItem(
                    client_item_id="stmt-1",
                    subject_client_item_id="doc-1",
                    predicate_key="description",
                    object_string="compact",
                )
            ],
        )
    )
    assert result.response_mode == BatchResponseMode.COMPACT
    assert result.created == []
    assert result.summary is not None
    assert result.summary.entities_created == 1
    assert result.summary.statements_created == 1
    assert len(result.entity_ids) == 1
    assert len(result.statement_ids) == 1
    assert result.identifiers_provisional is False


def test_assert_batch_full_small_backward_compatible(db_session: Session) -> None:
    _ensure_writer(db_session)
    result = BatchService(db_session).assert_batch(
        AssertBatchRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            response_mode=BatchResponseMode.FULL,
            entities=[
                BatchEntityItem(
                    client_item_id="doc-1",
                    canonical_name="Full Mode Doc",
                    class_key="Document",
                )
            ],
            statements=[
                BatchStatementItem(
                    client_item_id="stmt-1",
                    subject_client_item_id="doc-1",
                    predicate_key="name",
                    object_string="Full",
                )
            ],
        )
    )
    assert result.response_mode == BatchResponseMode.FULL
    assert len(result.created) == 2
    assert any(i.entity is not None for i in result.created)
    assert any(i.statement is not None for i in result.created)


def test_assert_batch_dry_run_ids_provisional_and_no_persist(db_session: Session) -> None:
    _ensure_writer(db_session)
    before = db_session.scalar(select(func.count()).select_from(Entity)) or 0
    result = BatchService(db_session).assert_batch(
        AssertBatchRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            dry_run=True,
            entities=[
                BatchEntityItem(
                    client_item_id="doc-1",
                    canonical_name="Provisional Dry Doc",
                    class_key="Document",
                )
            ],
            statements=[
                BatchStatementItem(
                    client_item_id="stmt-1",
                    subject_client_item_id="doc-1",
                    predicate_key="description",
                    object_string="dry",
                )
            ],
        )
    )
    assert result.dry_run is True
    assert result.status == BatchStatus.SUCCEEDED
    assert result.identifiers_provisional is True
    assert result.would_persist is True
    after = db_session.scalar(select(func.count()).select_from(Entity)) or 0
    assert after == before


def test_assert_batch_rejected_keeps_diagnostics(db_session: Session) -> None:
    _ensure_writer(db_session)
    result = BatchService(db_session).assert_batch(
        AssertBatchRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                BatchEntityItem(
                    client_item_id="doc-1",
                    canonical_name="Reject Doc",
                    class_key="Document",
                )
            ],
            statements=[
                BatchStatementItem(
                    client_item_id="stmt-1",
                    subject_client_item_id="doc-1",
                    predicate_key="notARealPredicate",
                    object_string="nope",
                )
            ],
        )
    )
    assert result.status == BatchStatus.FAILED
    assert result.response_mode == BatchResponseMode.COMPACT
    assert len(result.ontology_required) == 1
    assert result.ontology_required[0].error_code == "UNKNOWN_PREDICATE"
    assert result.summary is not None
    assert result.summary.ontology_required == 1


def test_assert_batch_idempotent_commit_replay(db_session: Session) -> None:
    _ensure_writer(db_session)
    request = AssertBatchRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key="compact-idem-1",
        entities=[
            BatchEntityItem(
                client_item_id="doc-1",
                canonical_name="Idem Compact Doc",
                class_key="Document",
            )
        ],
        statements=[
            BatchStatementItem(
                client_item_id="stmt-1",
                subject_client_item_id="doc-1",
                predicate_key="name",
                object_string="Stable",
            )
        ],
    )
    first = BatchService(db_session).assert_batch(request)
    second = BatchService(db_session).assert_batch(request)
    assert first.status == BatchStatus.SUCCEEDED
    assert second.status == BatchStatus.SUCCEEDED
    assert first.batch_id == second.batch_id
    assert first.entity_ids == second.entity_ids
    count = db_session.scalar(
        select(func.count()).select_from(Entity).where(Entity.canonical_name == "Idem Compact Doc")
    )
    assert count == 1


def test_tiny_budget_forces_bounded_without_status_flip() -> None:
    full = _synthetic_full_response(30, 100)
    # Force even compact id maps over a tiny budget.
    result = apply_response_mode(
        full,
        requested_mode=BatchResponseMode.COMPACT,
        budget_bytes=2_000,
    )
    assert result.status == BatchStatus.SUCCEEDED
    assert result.response_truncated is True
    assert result.entity_ids == []
    assert result.statement_ids == []
    assert result.summary is not None
    assert result.retrieval.get("bounded") is True


def test_settings_budget_default() -> None:
    get_settings.cache_clear()
    settings = Settings()
    assert settings.mcp_response_budget_bytes == 8 * 1024 * 1024
    get_settings.cache_clear()
