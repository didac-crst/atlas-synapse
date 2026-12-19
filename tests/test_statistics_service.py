"""Statistics Service, usage tracking, and reconciliation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.mcp.server import build_mcp_tools
from semantic_memory.mcp.tools import StatisticsMCPTools
from semantic_memory.models.capabilities import STATISTICS_READER_CAPABILITIES
from semantic_memory.schemas.statistics import (
    GetStatisticsBreakdownRequest,
    GetStatisticsRequest,
    GetStatisticsTimeseriesRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.statistics import StatisticsService
from semantic_memory.services.statistics.usage import (
    explicit_entity_id_from_mcp,
    rebuild_daily_aggregates,
    record_consumer_request,
    run_usage_maintenance,
)
from tests.test_learning import _ensure_actor


def _grant_statistics(session: Session, key: str) -> None:
    _ensure_actor(session, key)
    ActorService(session).union_capabilities(
        key, [cap.value for cap in STATISTICS_READER_CAPABILITIES]
    )


def test_empty_and_seeded_knowledge_statistics(db_session: Session) -> None:
    _grant_statistics(db_session, "reader")
    service = StatisticsService(db_session)
    values = {
        item.metric_id: item.value
        for item in service.get_statistics(GetStatisticsRequest(actor_key="reader"))
    }
    recon = service.reconcile()
    assert recon["ok"] is True
    assert values["knowledge.statement.total"] == (
        values["knowledge.statement.asserted"]
        + values["knowledge.statement.superseded"]
        + values["knowledge.statement.retracted"]
    )
    catalogue = service.catalogue("reader")
    assert any(metric.metric_id == "knowledge.entity.total" for metric in catalogue.metrics)


def test_knowledge_read_alone_cannot_read_statistics(db_session: Session) -> None:
    _ensure_actor(db_session, "reader")
    service = StatisticsService(db_session)
    try:
        service.get_statistics(GetStatisticsRequest(actor_key="reader"))
        raise AssertionError("knowledge.read must not authorize statistics")
    except Exception as exc:
        assert "statistics" in str(exc).lower() or "capability" in str(exc).lower()


def test_usage_capability_is_separate_from_knowledge_statistics(db_session: Session) -> None:
    _ensure_actor(db_session, "reader")
    ActorService(db_session).union_capabilities("reader", ["statistics.knowledge.read"])
    service = StatisticsService(db_session)
    values = service.get_statistics(
        GetStatisticsRequest(actor_key="reader", domain="knowledge")
    )
    assert values
    try:
        service.get_statistics(GetStatisticsRequest(actor_key="reader", domain="usage"))
        raise AssertionError("usage statistics require statistics.usage.read")
    except Exception as exc:
        assert "statistics.usage.read" in str(exc)


def test_breakdown_and_event_timeseries(db_session: Session) -> None:
    _grant_statistics(db_session, "reader")
    service = StatisticsService(db_session)
    breakdown = service.get_breakdown(
        GetStatisticsBreakdownRequest(
            actor_key="reader",
            metric_id="knowledge.ontology.class.total",
            group_by="used",
        )
    )
    assert breakdown.group_by == "used"
    series = service.get_timeseries(
        GetStatisticsTimeseriesRequest(
            actor_key="reader",
            metric_id="knowledge.entity.created",
        )
    )
    assert series.timezone == "UTC"
    try:
        service.get_timeseries(
            GetStatisticsTimeseriesRequest(
                actor_key="reader",
                metric_id="knowledge.entity.total",
            )
        )
        raise AssertionError("current inventory must not be exposed as historical state")
    except Exception as exc:
        assert "historical" in str(exc).lower() or "VALIDATION" in str(exc)


def test_usage_recording_and_http_statistics(client: TestClient, engine: Engine) -> None:
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SessionLocal() as session:
        _grant_statistics(session, "reader")
        session.commit()
    record_consumer_request(
        interface="mcp",
        operation_name="search_memory",
        actor_key="chatgpt",
        consumer_key="chatgpt",
        access_class="read",
        outcome="success",
        duration_ms=12.5,
        returned_entity_count=0,
        empty_result=True,
    )
    response = client.post("/v1/statistics", json={"actor_key": "reader"})
    assert response.status_code == 200
    body = response.json()
    by_id = {row["metric_id"]: row["value"] for row in body}
    assert "knowledge.entity.total" in by_id
    # HTTP middleware also records the statistics request itself.
    assert by_id["usage.request.total"] >= 1
    breakdown = client.post(
        "/v1/statistics/breakdown",
        json={
            "actor_key": "reader",
            "metric_id": "usage.request.total",
            "group_by": "operation",
        },
    )
    assert breakdown.status_code == 200


def test_undefined_ratios_are_null_not_zero(db_session: Session) -> None:
    _grant_statistics(db_session, "reader")
    values = {
        item.metric_id: item.value
        for item in StatisticsService(db_session).get_statistics(
            GetStatisticsRequest(
                actor_key="reader",
                metric_ids=[
                    "knowledge.provenance.coverage",
                    "ops.request.error_rate",
                    "ops.request.latency.avg_ms",
                ],
            )
        )
    }
    asserted = db_session.execute(
        text("SELECT count(*) FROM statement WHERE status = 'asserted'")
    ).scalar_one()
    if asserted == 0:
        assert values["knowledge.provenance.coverage"] is None
    else:
        assert values["knowledge.provenance.coverage"] is not None
    request_total = db_session.execute(
        text("SELECT coalesce(sum(request_count), 0) FROM usage_daily_aggregate")
    ).scalar_one()
    if request_total == 0:
        assert values["ops.request.error_rate"] is None
        assert values["ops.request.latency.avg_ms"] is None
    else:
        assert values["ops.request.error_rate"] is not None


def test_logical_writes_exclude_idempotent_retries(engine: Engine) -> None:
    key = f"retry-{uuid4()}"
    record_consumer_request(
        interface="mcp",
        operation_name="assert_statement",
        actor_key="chatgpt",
        consumer_key="chatgpt",
        access_class="write",
        outcome="success",
        duration_ms=4.0,
        idempotency_key=key,
    )
    record_consumer_request(
        interface="mcp",
        operation_name="assert_statement",
        actor_key="chatgpt",
        consumer_key="chatgpt",
        access_class="write",
        outcome="success",
        duration_ms=3.0,
        idempotency_key=key,
    )
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SessionLocal() as session:
        rows = session.execute(
            text(
                """
                SELECT attempt_kind, logical_write
                FROM consumer_request_event
                WHERE idempotency_key = :key
                ORDER BY occurred_at, id
                """
            ),
            {"key": key},
        ).all()
    assert [row[0] for row in rows] == ["first", "retry"]
    assert [row[1] for row in rows] == [True, False]


def test_retention_rebuilds_aggregates_before_deleting_raw(engine: Engine) -> None:
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    old = datetime.now(UTC) - timedelta(days=40)
    with SessionLocal() as session:
        session.execute(
            text(
                """
                INSERT INTO consumer_request_event (
                    id, occurred_at, interface, operation_name, actor_key, consumer_key,
                    access_class, outcome, duration_ms, returned_entity_count,
                    returned_statement_count, empty_result, attempt_kind, logical_write
                ) VALUES (
                    :id, :occurred_at, 'mcp', 'search_memory', 'chatgpt', 'chatgpt',
                    'read', 'success', 9.0, 0, 0, false, 'first', false
                )
                """
            ),
            {"id": uuid4(), "occurred_at": old},
        )
        session.commit()
    result = run_usage_maintenance()
    assert result["deleted_raw"] >= 1
    with SessionLocal() as session:
        remaining = session.execute(
            text(
                """
                SELECT count(*) FROM consumer_request_event
                WHERE occurred_at = :occurred_at
                """
            ),
            {"occurred_at": old},
        ).scalar_one()
        aggregated = session.execute(
            text(
                """
                SELECT coalesce(sum(request_count), 0)
                FROM usage_daily_aggregate
                WHERE day = :day AND operation_name = 'search_memory'
                """
            ),
            {"day": old.date()},
        ).scalar_one()
    assert remaining == 0
    assert aggregated >= 1
    second = run_usage_maintenance()
    assert second["deleted_raw"] == 0


def test_aggregation_survives_restart_retry_and_interrupted_rebuild(engine: Engine) -> None:
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    marker = f"agg-{uuid4()}"
    occurred = datetime.now(UTC) - timedelta(days=2)
    with SessionLocal() as session:
        session.execute(
            text(
                """
                INSERT INTO consumer_request_event (
                    id, occurred_at, interface, operation_name, actor_key, consumer_key,
                    access_class, outcome, duration_ms, returned_entity_count,
                    returned_statement_count, empty_result, attempt_kind, logical_write
                ) VALUES (
                    :id, :occurred_at, 'mcp', :operation_name, 'chatgpt', 'chatgpt',
                    'read', 'success', 7.0, 0, 0, false, 'first', false
                )
                """
            ),
            {"id": uuid4(), "occurred_at": occurred, "operation_name": marker},
        )
        session.commit()
        rebuild_daily_aggregates(session)
        session.commit()
        session.execute(
            text("DELETE FROM usage_daily_aggregate WHERE operation_name = :operation_name"),
            {"operation_name": marker},
        )
        session.commit()
    first = run_usage_maintenance()
    second = run_usage_maintenance()
    assert first["rebuilt_days"] >= 1
    assert second["deleted_raw"] == 0
    with SessionLocal() as session:
        aggregated = session.execute(
            text(
                """
                SELECT coalesce(sum(request_count), 0)
                FROM usage_daily_aggregate
                WHERE day = :day AND operation_name = :operation_name
                """
            ),
            {"day": occurred.date(), "operation_name": marker},
        ).scalar_one()
        rebuild_daily_aggregates(session)
        session.commit()
        rebuilt_again = session.execute(
            text(
                """
                SELECT coalesce(sum(request_count), 0)
                FROM usage_daily_aggregate
                WHERE day = :day AND operation_name = :operation_name
                """
            ),
            {"day": occurred.date(), "operation_name": marker},
        ).scalar_one()
    assert aggregated >= 1
    assert rebuilt_again == aggregated


def test_explicit_entity_tracking_covers_agent_reads() -> None:
    entity_id = uuid4()
    neighbor_id = uuid4()
    statement_id = uuid4()
    assert (
        explicit_entity_id_from_mcp("get_relevant_context", {"payload": {"entity_id": str(entity_id)}})
        == entity_id
    )
    assert explicit_entity_id_from_mcp("get_entity", {"entity_id": str(entity_id)}) == entity_id
    assert explicit_entity_id_from_mcp("search_memory", {"payload": {"query": "x"}}) is None
    assert (
        explicit_entity_id_from_mcp(
            "get_relevant_context",
            {"payload": {"query": "expanded context", "entity_id": None}},
        )
        is None
    )
    assert (
        explicit_entity_id_from_mcp(
            "get_relevant_context",
            {"payload": {"statement_id": str(statement_id)}},
        )
        is None
    )
    assert (
        explicit_entity_id_from_mcp(
            "get_relevant_context",
            {
                "payload": {"entity_id": str(entity_id)},
                "neighborhood": {"entity_id": str(neighbor_id)},
            },
        )
        == entity_id
    )
    names = {tool.name for tool in build_mcp_tools()}
    assert "get_entity" not in names
    assert "get_relevant_context" in names


def test_mcp_statistics_tools_are_registered() -> None:
    names = {tool.name for tool in build_mcp_tools()}
    assert {"get_statistics", "get_statistics_breakdown", "get_statistics_timeseries"} <= names


def test_mcp_statistics_read(db_session: Session) -> None:
    _grant_statistics(db_session, "chatgpt")
    result = StatisticsMCPTools(db_session).get_statistics({"metric_ids": ["knowledge.entity.total"]})
    assert "metrics" in result
    assert result["metrics"][0]["metric_id"] == "knowledge.entity.total"


def test_single_metric_does_not_compute_unrelated_catalogue(
    db_session: Session, engine: Engine
) -> None:
    from sqlalchemy import event

    _grant_statistics(db_session, "reader")
    statements: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001
        statements.append(str(statement))

    event.listen(engine, "before_cursor_execute", _capture)
    try:
        values = StatisticsService(db_session).get_statistics(
            GetStatisticsRequest(actor_key="reader", metric_ids=["knowledge.entity.total"])
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture)
    assert [item.metric_id for item in values] == ["knowledge.entity.total"]
    joined = "\n".join(statements).lower()
    assert "from entity" in joined
    assert "isolated" not in joined
    assert "from statement" not in joined
    assert "usage_daily_aggregate" not in joined
    overview_sql: list[str] = []

    def _capture_overview(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001
        overview_sql.append(str(statement))

    event.listen(engine, "before_cursor_execute", _capture_overview)
    try:
        overview = StatisticsService(db_session).get_statistics(
            GetStatisticsRequest(actor_key="reader", domain="knowledge")
        )
    finally:
        event.remove(engine, "before_cursor_execute", _capture_overview)
    assert any(item.metric_id == "knowledge.graph.isolated_entities" for item in overview)
    assert len(overview_sql) > len(statements)


def test_usage_payloads_are_not_stored(db_session: Session) -> None:
    columns = {
        row[0]
        for row in db_session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'consumer_request_event'"
            )
        )
    }
    assert "request_payload" not in columns
    assert "response_payload" not in columns
    assert "query" not in columns
    assert "idempotency_key" in columns
