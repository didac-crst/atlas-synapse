"""Best-effort consumer usage recording at the HTTP/MCP boundary."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.db import get_session_factory
from semantic_memory.models.statistics import ConsumerRequestEvent, UsageTelemetryStatus

logger = logging.getLogger(__name__)

WRITE_OPERATIONS = frozenset(
    {
        "assert_statement",
        "assert_batch",
        "stage_changes",
        "commit_changes",
        "correct_statement",
        "retract_statement",
        "repair_supersession_integrity",
        "ensure_source",
        "ingest_source_content",
        "answer_identity_clarification",
        "propose_class",
        "propose_predicate",
        "apply_ontology_proposal",
        "answer_semantic_clarification",
        "challenge_ontology_review",
        "acknowledge_notifications",
        "upsert_time_event",
        "delete_time_event",
        "create_learning_scope",
        "upsert_learning_scope_node",
        "publish_learning_scope",
        "clone_learning_scope_version",
        "enroll_learning_scope",
        "migrate_learning_enrollment",
        "upsert_learning_item",
        "record_learning_assessment",
        "correct_learning_assessment_result",
        "create_entity",
        "merge_entity",
        "add_entity_alias",
        "supersede_statement",
        "add_evidence",
        "apply_proposal",
        "report_feedback",
    }
)

HTTP_READ_POST_PREFIXES = (
    "/v1/learning/scopes/list",
    "/v1/learning/scopes/tree",
    "/v1/learning/enrollments/list",
    "/v1/learning/items/list",
    "/v1/learning/assessments/list",
    "/v1/learning/assessments/get",
    "/v1/learning/progress",
    "/v1/learning/mastery/as-of",
    "/v1/statistics",
    "/v1/search",
    "/v1/entities/search",
    "/v1/statements/search",
    "/v1/time-events/list",
    "/v1/time-events/get",
)

EXPLICIT_ENTITY_MCP_TOOLS = frozenset(
    {
        "get_entity",
        "get_relevant_context",
    }
)


def classify_mcp_operation(name: str) -> str:
    return "write" if name in WRITE_OPERATIONS else "read"


def classify_http_operation(method: str, path: str) -> str:
    method_u = method.upper()
    if method_u in {"GET", "HEAD", "OPTIONS"}:
        return "read"
    normalized = path.rstrip("/") or "/"
    if any(normalized.startswith(prefix) for prefix in HTTP_READ_POST_PREFIXES):
        return "read"
    if method_u == "POST" and normalized.endswith("/search"):
        return "read"
    return "write"


def http_operation_name(method: str, path: str) -> str:
    return f"{method.upper()} {path}"


def explicit_entity_id_from_http(method: str, path: str) -> uuid.UUID | None:
    if method.upper() != "GET":
        return None
    parts = path.strip("/").split("/")
    if len(parts) == 3 and parts[0] == "v1" and parts[1] == "entities":
        try:
            return uuid.UUID(parts[2])
        except ValueError:
            return None
    return None


def _parse_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


def explicit_entity_id_from_mcp(name: str, arguments: dict[str, Any]) -> uuid.UUID | None:
    """Record explicit entity retrieval. Neighborhood expansion is excluded.

    ``get_relevant_context`` records only a caller-supplied ``entity_id``.
    Query-only or statement-only context may expand a focus entity internally;
    that expanded identity is not an explicit entity access.
    """
    if name not in EXPLICIT_ENTITY_MCP_TOOLS:
        return None
    payload = arguments.get("payload") if isinstance(arguments.get("payload"), dict) else arguments
    if not isinstance(payload, dict):
        return None
    if name == "get_relevant_context":
        return _parse_uuid(payload.get("entity_id"))
    return _parse_uuid(payload.get("entity_id") or payload.get("id"))


def correlation_from_mapping(payload: dict[str, Any] | None) -> tuple[uuid.UUID | None, uuid.UUID | None, str | None]:
    if not isinstance(payload, dict):
        return None, None, None
    request_id = _parse_uuid(payload.get("request_id"))
    trace_id = _parse_uuid(payload.get("trace_id"))
    raw_key = payload.get("idempotency_key")
    idempotency_key = raw_key if isinstance(raw_key, str) and raw_key else None
    return request_id, trace_id, idempotency_key


def correlation_from_http_body(body: bytes, content_type: str) -> tuple[uuid.UUID | None, uuid.UUID | None, str | None]:
    if not body or "application/json" not in content_type:
        return None, None, None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    return correlation_from_mapping(payload)


def summarize_payload(payload: Any) -> tuple[int, int, bool]:
    """Count returned entities/statements without retaining payload content."""
    entity_count = 0
    statement_count = 0
    if isinstance(payload, list):
        if payload and isinstance(payload[0], dict):
            sample = payload[0]
            if "canonical_name" in sample or "entity_id" in sample:
                entity_count = len(payload)
            elif "predicate_id" in sample or "statement_id" in sample:
                statement_count = len(payload)
        return entity_count, statement_count, len(payload) == 0
    if not isinstance(payload, dict):
        return 0, 0, False
    if payload.get("error_code"):
        return 0, 0, False
    for key in ("hits", "entities", "results"):
        rows = payload.get(key)
        if isinstance(rows, list):
            entity_count = max(entity_count, len(rows))
    for key in ("statements",):
        rows = payload.get(key)
        if isinstance(rows, list):
            statement_count = max(statement_count, len(rows))
    if "canonical_name" in payload and ("id" in payload or "entity_id" in payload):
        entity_count = max(entity_count, 1)
    if "predicate_id" in payload or "statement_id" in payload:
        statement_count = max(statement_count, 1)
    empty = entity_count == 0 and statement_count == 0 and any(
        key in payload for key in ("hits", "entities", "results", "statements")
    )
    return entity_count, statement_count, empty


def _status_row(session: Session) -> UsageTelemetryStatus:
    row = session.get(UsageTelemetryStatus, 1)
    if row is None:
        row = UsageTelemetryStatus(id=1, recorded_count=0, dropped_count=0)
        session.add(row)
        session.flush()
    return row


def _mark_dropped(error: str) -> None:
    session: Session | None = None
    try:
        session = get_session_factory()()
        row = _status_row(session)
        row.dropped_count = int(row.dropped_count) + 1
        row.last_dropped_at = datetime.now(UTC)
        row.last_error = error[:500]
        session.commit()
    except Exception:
        logger.warning("usage telemetry drop counter failed", extra={"error": error})
        if session is not None:
            session.rollback()
    finally:
        if session is not None:
            session.close()


def _classify_attempt(
    session: Session,
    *,
    actor_key: str | None,
    operation_name: str,
    idempotency_key: str | None,
    access_class: str,
    outcome: str,
) -> tuple[str, bool]:
    if not idempotency_key:
        logical = access_class == "write" and outcome == "success"
        return "first", logical
    prior = session.scalar(
        select(ConsumerRequestEvent.id).where(
            ConsumerRequestEvent.actor_key == actor_key,
            ConsumerRequestEvent.operation_name == operation_name,
            ConsumerRequestEvent.idempotency_key == idempotency_key,
        )
    )
    prior_success = session.scalar(
        select(ConsumerRequestEvent.id).where(
            ConsumerRequestEvent.actor_key == actor_key,
            ConsumerRequestEvent.operation_name == operation_name,
            ConsumerRequestEvent.idempotency_key == idempotency_key,
            ConsumerRequestEvent.access_class == "write",
            ConsumerRequestEvent.outcome == "success",
        )
    )
    attempt_kind = "retry" if prior is not None else "first"
    logical = (
        access_class == "write" and outcome == "success" and prior_success is None
    )
    return attempt_kind, logical


def record_consumer_request(
    *,
    interface: str,
    operation_name: str,
    actor_key: str | None,
    consumer_key: str,
    access_class: str,
    outcome: str,
    duration_ms: float,
    returned_entity_count: int = 0,
    returned_statement_count: int = 0,
    empty_result: bool = False,
    explicit_entity_id: uuid.UUID | None = None,
    request_id: uuid.UUID | None = None,
    trace_id: uuid.UUID | None = None,
    idempotency_key: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Insert one usage event and bump the daily aggregate. Never raises."""
    cfg = settings or get_settings()
    if not cfg.usage_tracking_enabled:
        return
    session: Session | None = None
    try:
        session = get_session_factory()()
        now = datetime.now(UTC)
        attempt_kind, logical_write = _classify_attempt(
            session,
            actor_key=actor_key,
            operation_name=operation_name,
            idempotency_key=idempotency_key,
            access_class=access_class,
            outcome=outcome,
        )
        event = ConsumerRequestEvent(
            occurred_at=now,
            interface=interface,
            operation_name=operation_name,
            actor_key=actor_key,
            consumer_key=consumer_key,
            access_class=access_class,
            outcome=outcome,
            duration_ms=Decimal(str(round(duration_ms, 3))),
            returned_entity_count=returned_entity_count,
            returned_statement_count=returned_statement_count,
            empty_result=empty_result,
            explicit_entity_id=explicit_entity_id,
            request_id=request_id,
            trace_id=trace_id,
            idempotency_key=idempotency_key,
            attempt_kind=attempt_kind,
            logical_write=logical_write,
        )
        session.add(event)
        session.execute(
            text(
                """
                INSERT INTO usage_daily_aggregate (
                    id, day, interface, operation_name, actor_key, access_class, outcome,
                    request_count, empty_result_count, returned_entity_sum,
                    returned_statement_sum, duration_ms_sum, duration_ms_max,
                    logical_write_count, retry_count
                ) VALUES (
                    :id, :day, :interface, :operation_name, :actor_key, :access_class, :outcome,
                    1, :empty_result_count, :returned_entity_sum,
                    :returned_statement_sum, :duration_ms, :duration_ms,
                    :logical_write_count, :retry_count
                )
                ON CONFLICT ON CONSTRAINT uq_usage_daily_aggregate_bucket
                DO UPDATE SET
                    request_count = usage_daily_aggregate.request_count + 1,
                    empty_result_count = usage_daily_aggregate.empty_result_count
                        + EXCLUDED.empty_result_count,
                    returned_entity_sum = usage_daily_aggregate.returned_entity_sum
                        + EXCLUDED.returned_entity_sum,
                    returned_statement_sum = usage_daily_aggregate.returned_statement_sum
                        + EXCLUDED.returned_statement_sum,
                    duration_ms_sum = usage_daily_aggregate.duration_ms_sum
                        + EXCLUDED.duration_ms_sum,
                    duration_ms_max = GREATEST(
                        usage_daily_aggregate.duration_ms_max, EXCLUDED.duration_ms_max
                    ),
                    logical_write_count = usage_daily_aggregate.logical_write_count
                        + EXCLUDED.logical_write_count,
                    retry_count = usage_daily_aggregate.retry_count + EXCLUDED.retry_count
                """
            ),
            {
                "id": uuid.uuid4(),
                "day": now.date(),
                "interface": interface,
                "operation_name": operation_name,
                "actor_key": actor_key or "",
                "access_class": access_class,
                "outcome": outcome,
                "empty_result_count": 1 if empty_result else 0,
                "returned_entity_sum": returned_entity_count,
                "returned_statement_sum": returned_statement_count,
                "duration_ms": Decimal(str(round(duration_ms, 3))),
                "logical_write_count": 1 if logical_write else 0,
                "retry_count": 1 if attempt_kind == "retry" else 0,
            },
        )
        status = _status_row(session)
        status.recorded_count = int(status.recorded_count) + 1
        status.last_recorded_at = now
        session.commit()
    except Exception as exc:
        logger.warning("usage telemetry write failed", exc_info=True)
        if session is not None:
            session.rollback()
        _mark_dropped(str(exc))
    finally:
        if session is not None:
            session.close()


def rebuild_daily_aggregates(session: Session, *, from_day: datetime | None = None) -> int:
    """Idempotently rebuild daily aggregates for days that still have raw events."""
    params: dict[str, Any] = {}
    day_filter = ""
    if from_day is not None:
        day_filter = "WHERE occurred_at >= :from_day"
        params["from_day"] = from_day
    days = [
        row[0]
        for row in session.execute(
            text(
                f"""
                SELECT DISTINCT (occurred_at AT TIME ZONE 'UTC')::date AS day
                FROM consumer_request_event
                {day_filter}
                """
            ),
            params,
        )
    ]
    rebuilt = 0
    for day in days:
        session.execute(
            text("DELETE FROM usage_daily_aggregate WHERE day = :day"),
            {"day": day},
        )
        session.execute(
            text(
                """
                INSERT INTO usage_daily_aggregate (
                    id, day, interface, operation_name, actor_key, access_class, outcome,
                    request_count, empty_result_count, returned_entity_sum,
                    returned_statement_sum, duration_ms_sum, duration_ms_max,
                    logical_write_count, retry_count
                )
                SELECT
                    gen_random_uuid(),
                    (occurred_at AT TIME ZONE 'UTC')::date,
                    interface,
                    operation_name,
                    coalesce(actor_key, ''),
                    access_class,
                    outcome,
                    count(*),
                    count(*) FILTER (WHERE empty_result IS TRUE),
                    coalesce(sum(returned_entity_count), 0),
                    coalesce(sum(returned_statement_count), 0),
                    coalesce(sum(duration_ms), 0),
                    coalesce(max(duration_ms), 0),
                    count(*) FILTER (WHERE logical_write IS TRUE),
                    count(*) FILTER (WHERE attempt_kind = 'retry')
                FROM consumer_request_event
                WHERE (occurred_at AT TIME ZONE 'UTC')::date = :day
                GROUP BY 2, 3, 4, 5, 6, 7
                """
            ),
            {"day": day},
        )
        rebuilt += 1
    return rebuilt


def apply_raw_retention(session: Session, *, retention_days: int) -> int:
    """Delete raw events only after their UTC day aggregates have been rebuilt.

    Retention is applied on UTC day boundaries so a later rebuild cannot shrink
    a day whose older raw events have already been removed.
    """
    rebuild_daily_aggregates(session)
    cutoff_day = (datetime.now(UTC) - timedelta(days=retention_days)).date()
    result = session.execute(
        text(
            """
            DELETE FROM consumer_request_event
            WHERE (occurred_at AT TIME ZONE 'UTC')::date < :cutoff_day
            """
        ),
        {"cutoff_day": cutoff_day},
    )
    status = _status_row(session)
    status.last_maintenance_at = datetime.now(UTC)
    return int(result.rowcount or 0)


def run_usage_maintenance(settings: Settings | None = None) -> dict[str, int]:
    """Scheduled aggregation then retention. Safe to run repeatedly."""
    cfg = settings or get_settings()
    session = get_session_factory()()
    try:
        rebuilt = rebuild_daily_aggregates(session)
        deleted = apply_raw_retention(session, retention_days=cfg.usage_raw_retention_days)
        session.commit()
        return {"rebuilt_days": rebuilt, "deleted_raw": deleted}
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
