"""Deterministic read-only Statistics Service."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.capabilities import (
    DOMAIN_STATISTICS_CAPABILITY,
    STATISTICS_READER_CAPABILITIES,
    Capability,
)
from semantic_memory.schemas.statistics import (
    GetStatisticsBreakdownRequest,
    GetStatisticsRequest,
    GetStatisticsTimeseriesRequest,
    MetricDefinitionView,
    StatisticValueView,
    StatisticsBreakdownRow,
    StatisticsBreakdownView,
    StatisticsCatalogueView,
    StatisticsTimeseriesPoint,
    StatisticsTimeseriesView,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.statistics.catalogue import (
    BREAKDOWN_METRIC_IDS,
    CATALOGUE_BY_ID,
    DEFINITION_VERSION,
    METRIC_CATALOGUE,
    SCALAR_METRIC_IDS,
    TIMESERIES_METRIC_IDS,
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_datetime(value: datetime | date | None, *, end: bool = False) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if end:
        return datetime.combine(value + timedelta(days=1), time.min, tzinfo=UTC)
    return datetime.combine(value, time.min, tzinfo=UTC)


class StatisticsService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)

    def catalogue(self, actor_key: str) -> StatisticsCatalogueView:
        actor = self._require_any_statistics(actor_key)
        metrics = [
            metric
            for metric in METRIC_CATALOGUE
            if self._actors.has_capability(actor, DOMAIN_STATISTICS_CAPABILITY[metric.domain])
        ]
        return StatisticsCatalogueView(metrics=metrics)

    def get_statistics(self, request: GetStatisticsRequest) -> list[StatisticValueView]:
        actor = self._require_any_statistics(request.actor_key)
        metric_ids = request.metric_ids or [
            metric.metric_id
            for metric in METRIC_CATALOGUE
            if metric.state_kind == "current"
            and (request.domain is None or metric.domain == request.domain)
        ]
        as_of = _utcnow()
        selected: list[tuple[str, MetricDefinitionView]] = []
        for metric_id in metric_ids:
            metric = self._metric(metric_id)
            if request.metric_ids is None and not self._actors.has_capability(
                actor, DOMAIN_STATISTICS_CAPABILITY[metric.domain]
            ):
                continue
            self._require_domain(actor, metric.domain)
            if metric_id not in SCALAR_METRIC_IDS:
                raise ValidationFailedError(
                    "Metric is not a current scalar; use breakdown or timeseries",
                    details={"metric_id": metric_id},
                )
            if request.domain is not None and metric.domain != request.domain:
                continue
            selected.append((metric_id, metric))
        scalars = self._scalar_values([metric_id for metric_id, _ in selected])
        values: list[StatisticValueView] = []
        for metric_id, metric in selected:
            value = scalars[metric_id]
            notes = metric.definition
            if value is None:
                notes = f"{metric.definition} Undefined for the current population; not zero."
            values.append(
                StatisticValueView(
                    metric_id=metric_id,
                    value=value,
                    as_of=as_of,
                    freshness=metric.freshness,
                    definition_version=DEFINITION_VERSION,
                    notes=notes,
                )
            )
        return values

    def get_breakdown(self, request: GetStatisticsBreakdownRequest) -> StatisticsBreakdownView:
        actor = self._require_any_statistics(request.actor_key)
        metric = self._metric(request.metric_id)
        self._require_domain(actor, metric.domain)
        if request.metric_id not in BREAKDOWN_METRIC_IDS:
            raise ValidationFailedError(
                "Metric does not support breakdowns",
                details={"metric_id": request.metric_id},
            )
        group_by = request.group_by or metric.grouping_dimensions[0]
        if group_by not in metric.grouping_dimensions:
            raise ValidationFailedError(
                "Unsupported grouping dimension",
                details={
                    "metric_id": request.metric_id,
                    "group_by": group_by,
                    "allowed": metric.grouping_dimensions,
                },
            )
        if request.metric_id.startswith("usage.") and group_by == "actor":
            self._actors.require_capability(actor, Capability.ADMIN)
        rows = self._breakdown_rows(request.metric_id, group_by, request.filters)
        return StatisticsBreakdownView(
            metric_id=request.metric_id,
            as_of=_utcnow(),
            freshness=metric.freshness,
            definition_version=DEFINITION_VERSION,
            group_by=group_by,
            rows=rows,
            notes=metric.definition,
        )

    def get_timeseries(self, request: GetStatisticsTimeseriesRequest) -> StatisticsTimeseriesView:
        actor = self._require_any_statistics(request.actor_key)
        metric = self._metric(request.metric_id)
        self._require_domain(actor, metric.domain)
        if request.metric_id not in TIMESERIES_METRIC_IDS:
            raise ValidationFailedError(
                "Metric is not a historical event series. "
                "Creation timestamps cannot reconstruct historical state.",
                details={"metric_id": request.metric_id, "state_kind": metric.state_kind},
            )
        start = _as_datetime(request.start) or (_utcnow() - timedelta(days=30))
        end = _as_datetime(request.end, end=True) or (_utcnow() + timedelta(days=1))
        points = self._timeseries_points(request.metric_id, start, end)
        return StatisticsTimeseriesView(
            metric_id=request.metric_id,
            as_of=_utcnow(),
            freshness=metric.freshness,
            definition_version=DEFINITION_VERSION,
            points=points,
            notes=metric.time_semantics,
        )

    def reconcile(self) -> dict[str, Any]:
        """Compare catalogue totals with independent COUNT(*) checks."""
        scalars = self._scalar_values(
            [
                "knowledge.entity.total",
                "knowledge.statement.total",
                "knowledge.statement.asserted",
                "knowledge.statement.superseded",
                "knowledge.statement.retracted",
                "knowledge.relationship.asserted",
                "knowledge.attribute.asserted",
            ]
        )
        entity_total = self._count("SELECT count(*) FROM entity")
        statement_total = self._count("SELECT count(*) FROM statement")
        asserted = self._count("SELECT count(*) FROM statement WHERE status = 'asserted'")
        superseded = self._count("SELECT count(*) FROM statement WHERE status = 'superseded'")
        retracted = self._count("SELECT count(*) FROM statement WHERE status = 'retracted'")
        checks = {
            "entity_total": scalars["knowledge.entity.total"] == entity_total,
            "statement_total": scalars["knowledge.statement.total"] == statement_total,
            "statement_partition": statement_total == asserted + superseded + retracted,
            "statement_parts": (
                scalars["knowledge.statement.asserted"] == asserted
                and scalars["knowledge.statement.superseded"] == superseded
                and scalars["knowledge.statement.retracted"] == retracted
            ),
            "relationship_plus_attribute_equals_asserted": (
                scalars["knowledge.relationship.asserted"]
                + scalars["knowledge.attribute.asserted"]
                == asserted
            ),
        }
        return {"ok": all(checks.values()), "checks": checks}

    def _require_any_statistics(self, actor_key: str):
        actor = self._actors.require_active_actor(actor_key)
        self._actors.require_any_capability(actor, list(STATISTICS_READER_CAPABILITIES))
        return actor

    def _require_domain(self, actor, domain: str) -> None:
        self._actors.require_capability(actor, DOMAIN_STATISTICS_CAPABILITY[domain])

    def _metric(self, metric_id: str) -> MetricDefinitionView:
        metric = CATALOGUE_BY_ID.get(metric_id)
        if metric is None:
            raise ValidationFailedError(
                "Unknown metric_id",
                details={"metric_id": metric_id},
            )
        return metric

    def _count(self, sql: str, params: dict[str, Any] | None = None) -> int:
        return int(self._session.execute(text(sql), params or {}).scalar_one())

    def _scalar(self, sql: str, params: dict[str, Any] | None = None) -> float | int | None:
        value = self._session.execute(text(sql), params or {}).scalar_one()
        if value is None:
            return 0
        if isinstance(value, float):
            return value
        try:
            as_float = float(value)
        except (TypeError, ValueError):
            return 0
        if as_float.is_integer():
            return int(as_float)
        return as_float

    def _scalar_values(
        self, metric_ids: list[str] | None = None
    ) -> dict[str, float | int | None]:
        """Compute only the requested current scalars.

        Overview requests still compute the authorized catalogue. A single
        metric request must not pay for unrelated graph or usage queries.
        """
        needed = set(SCALAR_METRIC_IDS if metric_ids is None else metric_ids)
        values: dict[str, float | int | None] = {}

        def want(*ids: str) -> bool:
            return any(metric_id in needed for metric_id in ids)

        if "knowledge.entity.total" in needed:
            values["knowledge.entity.total"] = self._count("SELECT count(*) FROM entity")
        entity_status_ids = {
            "knowledge.entity.active": "active",
            "knowledge.entity.deprecated": "deprecated",
            "knowledge.entity.merged": "merged",
        }
        if want(*entity_status_ids):
            status_counts = {
                row[0]: int(row[1])
                for row in self._session.execute(
                    text("SELECT status, count(*) FROM entity GROUP BY status")
                )
            }
            for metric_id, status in entity_status_ids.items():
                if metric_id in needed:
                    values[metric_id] = status_counts.get(status, 0)
        if "knowledge.statement.total" in needed:
            values["knowledge.statement.total"] = self._count(
                "SELECT count(*) FROM statement"
            )
        statement_status_ids = {
            "knowledge.statement.asserted": "asserted",
            "knowledge.statement.superseded": "superseded",
            "knowledge.statement.retracted": "retracted",
        }
        asserted: int | None = None
        if want(*statement_status_ids, "knowledge.provenance.coverage"):
            statement_counts = {
                row[0]: int(row[1])
                for row in self._session.execute(
                    text("SELECT status, count(*) FROM statement GROUP BY status")
                )
            }
            asserted = statement_counts.get("asserted", 0)
            for metric_id, status in statement_status_ids.items():
                if metric_id in needed:
                    values[metric_id] = statement_counts.get(status, 0)
        if "knowledge.relationship.asserted" in needed:
            values["knowledge.relationship.asserted"] = self._count(
                """
                SELECT count(*) FROM statement
                WHERE status = 'asserted' AND object_entity_id IS NOT NULL
                """
            )
        if "knowledge.attribute.asserted" in needed:
            values["knowledge.attribute.asserted"] = self._count(
                """
                SELECT count(*) FROM statement
                WHERE status = 'asserted' AND object_entity_id IS NULL
                """
            )
        if "knowledge.ontology.class.total" in needed:
            values["knowledge.ontology.class.total"] = self._count(
                "SELECT count(*) FROM ontology_class"
            )
        if "knowledge.ontology.predicate.total" in needed:
            values["knowledge.ontology.predicate.total"] = self._count(
                "SELECT count(*) FROM ontology_predicate"
            )
        if "knowledge.ontology.proposal.pending" in needed:
            values["knowledge.ontology.proposal.pending"] = self._count(
                """
                SELECT count(*) FROM ontology_proposal
                WHERE status IN ('draft', 'submitted', 'in_review')
                """
            )
        if "knowledge.provenance.source.total" in needed:
            values["knowledge.provenance.source.total"] = self._count(
                "SELECT count(*) FROM source"
            )
        if "knowledge.provenance.source_content.total" in needed:
            values["knowledge.provenance.source_content.total"] = self._count(
                "SELECT count(*) FROM source_content_revision"
            )
        if "knowledge.provenance.evidence.total" in needed:
            values["knowledge.provenance.evidence.total"] = self._count(
                "SELECT count(*) FROM statement_evidence"
            )
        if "knowledge.provenance.coverage" in needed:
            if asserted is None:
                asserted = self._count(
                    "SELECT count(*) FROM statement WHERE status = 'asserted'"
                )
            evidenced = self._count(
                """
                SELECT count(*) FROM statement s
                WHERE s.status = 'asserted'
                  AND EXISTS (
                    SELECT 1 FROM statement_evidence e WHERE e.statement_id = s.id
                  )
                """
            )
            values["knowledge.provenance.coverage"] = (
                None if asserted == 0 else round(evidenced / asserted, 6)
            )
        if "knowledge.graph.isolated_entities" in needed:
            values["knowledge.graph.isolated_entities"] = self._count(
                """
                SELECT count(*) FROM entity e
                WHERE e.status = 'active'
                  AND NOT EXISTS (
                    SELECT 1 FROM statement s
                    WHERE s.status = 'asserted'
                      AND s.object_entity_id IS NOT NULL
                      AND (s.subject_entity_id = e.id OR s.object_entity_id = e.id)
                  )
                """
            )
        if "knowledge.graph.connected_entities" in needed:
            values["knowledge.graph.connected_entities"] = self._count(
                """
                SELECT count(*) FROM entity e
                WHERE e.status = 'active'
                  AND EXISTS (
                    SELECT 1 FROM statement s
                    WHERE s.status = 'asserted'
                      AND s.object_entity_id IS NOT NULL
                      AND (s.subject_entity_id = e.id OR s.object_entity_id = e.id)
                  )
                """
            )
        if "knowledge.time_event.total" in needed:
            values["knowledge.time_event.total"] = self._count(
                "SELECT count(*) FROM time_event"
            )
        if "knowledge.learning.scope.total" in needed:
            values["knowledge.learning.scope.total"] = self._count(
                "SELECT count(*) FROM learning_scope"
            )
        if "knowledge.learning.enrollment.total" in needed:
            values["knowledge.learning.enrollment.total"] = self._count(
                "SELECT count(*) FROM learning_enrollment"
            )
        if "knowledge.learning.item.total" in needed:
            values["knowledge.learning.item.total"] = self._count(
                "SELECT count(*) FROM learning_item"
            )
        if "knowledge.learning.assessment.total" in needed:
            values["knowledge.learning.assessment.total"] = self._count(
                "SELECT count(*) FROM learning_assessment"
            )
        if "knowledge.learning.mastery.assessed_items" in needed:
            values["knowledge.learning.mastery.assessed_items"] = self._count(
                "SELECT count(*) FROM learning_item WHERE current_mastery IS NOT NULL"
            )
        if "ops.execution_plan.total" in needed:
            values["ops.execution_plan.total"] = self._count(
                "SELECT count(*) FROM execution_plan"
            )
        if "ops.notification.total" in needed:
            values["ops.notification.total"] = self._count(
                "SELECT count(*) FROM notification"
            )
        if "ops.operation.success" in needed:
            values["ops.operation.success"] = self._count(
                "SELECT count(*) FROM operation_log WHERE status = 'success'"
            )
        if "ops.worker.queue_depth" in needed:
            values["ops.worker.queue_depth"] = self._count(
                """
                SELECT count(*) FROM execution_plan
                WHERE status IN ('accepted', 'preparing', 'ready', 'committing')
                """
            )

        request_total: int | None = None
        if want(
            "usage.request.total",
            "ops.request.error_rate",
            "ops.request.latency.avg_ms",
        ):
            request_total = self._count(
                "SELECT coalesce(sum(request_count), 0) FROM usage_daily_aggregate"
            )
        if "usage.request.total" in needed:
            values["usage.request.total"] = request_total or 0
        if "usage.request.read" in needed:
            values["usage.request.read"] = self._count(
                """
                SELECT coalesce(sum(request_count), 0) FROM usage_daily_aggregate
                WHERE access_class = 'read'
                """
            )
        if "usage.request.write" in needed:
            values["usage.request.write"] = self._count(
                """
                SELECT coalesce(sum(request_count), 0) FROM usage_daily_aggregate
                WHERE access_class = 'write'
                """
            )
        if "usage.write.logical" in needed:
            values["usage.write.logical"] = self._count(
                "SELECT coalesce(sum(logical_write_count), 0) FROM usage_daily_aggregate"
            )
        if "usage.request.retry" in needed:
            values["usage.request.retry"] = self._count(
                "SELECT coalesce(sum(retry_count), 0) FROM usage_daily_aggregate"
            )
        if "usage.request.empty_search" in needed:
            values["usage.request.empty_search"] = self._count(
                "SELECT coalesce(sum(empty_result_count), 0) FROM usage_daily_aggregate"
            )
        if "usage.entity.explicit_access" in needed:
            values["usage.entity.explicit_access"] = self._count(
                """
                SELECT count(*) FROM consumer_request_event
                WHERE explicit_entity_id IS NOT NULL
                """
            )
        if "ops.request.latency.avg_ms" in needed:
            latency = self._session.execute(
                text(
                    """
                    SELECT CASE WHEN coalesce(sum(request_count), 0) = 0 THEN NULL
                           ELSE sum(duration_ms_sum) / sum(request_count) END
                    FROM usage_daily_aggregate
                    """
                )
            ).scalar_one()
            values["ops.request.latency.avg_ms"] = (
                None if latency is None else round(float(latency), 3)
            )
        if "ops.request.error_rate" in needed:
            error_total = self._count(
                """
                SELECT coalesce(sum(request_count), 0) FROM usage_daily_aggregate
                WHERE outcome <> 'success'
                """
            )
            if request_total is None:
                request_total = self._count(
                    "SELECT coalesce(sum(request_count), 0) FROM usage_daily_aggregate"
                )
            values["ops.request.error_rate"] = (
                None if request_total == 0 else round(error_total / request_total, 6)
            )
        if "ops.telemetry.recorded" in needed:
            values["ops.telemetry.recorded"] = self._count(
                "SELECT coalesce(recorded_count, 0) FROM usage_telemetry_status WHERE id = 1"
            )
        if "ops.telemetry.dropped" in needed:
            values["ops.telemetry.dropped"] = self._count(
                "SELECT coalesce(dropped_count, 0) FROM usage_telemetry_status WHERE id = 1"
            )
        missing = needed - set(values)
        if missing:
            raise ValidationFailedError(
                "Unknown or unsupported scalar metric_id",
                details={"metric_ids": sorted(missing)},
            )
        return values

    def _breakdown_rows(
        self, metric_id: str, group_by: str, filters: dict[str, Any]
    ) -> list[StatisticsBreakdownRow]:
        sql, params = self._breakdown_sql(metric_id, group_by, filters)
        rows = self._session.execute(text(sql), params).mappings().all()
        out: list[StatisticsBreakdownRow] = []
        for row in rows:
            key = {k: row[k] for k in row.keys() if k != "value"}
            value = row["value"]
            out.append(
                StatisticsBreakdownRow(
                    key=key,
                    value=int(value) if float(value).is_integer() else float(value),
                )
            )
        return out

    def _breakdown_sql(
        self, metric_id: str, group_by: str, filters: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        _ = filters
        queries: dict[tuple[str, str], str] = {
            (
                "knowledge.relationship.asserted",
                "predicate",
            ): """
                SELECT p.key AS predicate, count(*) AS value
                FROM statement s
                JOIN ontology_predicate p ON p.id = s.predicate_id
                WHERE s.status = 'asserted' AND s.object_entity_id IS NOT NULL
                GROUP BY p.key
                ORDER BY value DESC, p.key
            """,
            (
                "knowledge.relationship.asserted",
                "source_class",
            ): """
                SELECT c.key AS source_class, count(*) AS value
                FROM statement s
                JOIN entity_type et ON et.entity_id = s.subject_entity_id
                JOIN ontology_class c ON c.id = et.class_id
                WHERE s.status = 'asserted' AND s.object_entity_id IS NOT NULL
                GROUP BY c.key
                ORDER BY value DESC, c.key
            """,
            (
                "knowledge.relationship.asserted",
                "target_class",
            ): """
                SELECT c.key AS target_class, count(*) AS value
                FROM statement s
                JOIN entity_type et ON et.entity_id = s.object_entity_id
                JOIN ontology_class c ON c.id = et.class_id
                WHERE s.status = 'asserted' AND s.object_entity_id IS NOT NULL
                GROUP BY c.key
                ORDER BY value DESC, c.key
            """,
            (
                "knowledge.attribute.asserted",
                "predicate",
            ): """
                SELECT p.key AS predicate, count(*) AS value
                FROM statement s
                JOIN ontology_predicate p ON p.id = s.predicate_id
                WHERE s.status = 'asserted' AND s.object_entity_id IS NULL
                GROUP BY p.key
                ORDER BY value DESC, p.key
            """,
            (
                "knowledge.attribute.asserted",
                "entity_class",
            ): """
                SELECT c.key AS entity_class, count(*) AS value
                FROM statement s
                JOIN entity_type et ON et.entity_id = s.subject_entity_id
                JOIN ontology_class c ON c.id = et.class_id
                WHERE s.status = 'asserted' AND s.object_entity_id IS NULL
                GROUP BY c.key
                ORDER BY value DESC, c.key
            """,
            (
                "knowledge.attribute.asserted",
                "value_type",
            ): """
                SELECT CASE
                    WHEN object_string IS NOT NULL THEN 'string'
                    WHEN object_number IS NOT NULL THEN 'number'
                    WHEN object_boolean IS NOT NULL THEN 'boolean'
                    WHEN object_datetime IS NOT NULL THEN 'datetime'
                    WHEN object_json IS NOT NULL THEN 'json'
                    ELSE 'unknown'
                END AS value_type, count(*) AS value
                FROM statement
                WHERE status = 'asserted' AND object_entity_id IS NULL
                GROUP BY 1
                ORDER BY value DESC, value_type
            """,
            (
                "knowledge.ontology.class.total",
                "used",
            ): """
                SELECT CASE WHEN EXISTS (
                    SELECT 1 FROM entity_type et WHERE et.class_id = c.id
                ) THEN 'used' ELSE 'unused' END AS used, count(*) AS value
                FROM ontology_class c
                GROUP BY 1
                ORDER BY used
            """,
            (
                "knowledge.ontology.predicate.total",
                "used",
            ): """
                SELECT CASE WHEN EXISTS (
                    SELECT 1 FROM statement s WHERE s.predicate_id = p.id
                ) THEN 'used' ELSE 'unused' END AS used, count(*) AS value
                FROM ontology_predicate p
                GROUP BY 1
                ORDER BY used
            """,
            (
                "knowledge.graph.connected_entities",
                "degree",
            ): """
                SELECT degree, count(*) AS value FROM (
                    SELECT e.id,
                           (
                             SELECT count(*) FROM statement s
                             WHERE s.status = 'asserted'
                               AND s.object_entity_id IS NOT NULL
                               AND (s.subject_entity_id = e.id OR s.object_entity_id = e.id)
                           ) AS degree
                    FROM entity e
                    WHERE e.status = 'active'
                ) d
                WHERE degree > 0
                GROUP BY degree
                ORDER BY degree
            """,
            (
                "knowledge.time_event.total",
                "precision",
            ): """
                SELECT precision, count(*) AS value
                FROM time_event
                GROUP BY precision
                ORDER BY precision
            """,
            (
                "ops.execution_plan.total",
                "status",
            ): """
                SELECT status, count(*) AS value
                FROM execution_plan
                GROUP BY status
                ORDER BY status
            """,
            (
                "usage.request.total",
                "interface",
            ): """
                SELECT interface, coalesce(sum(request_count), 0) AS value
                FROM usage_daily_aggregate
                GROUP BY interface
                ORDER BY interface
            """,
            (
                "usage.request.total",
                "operation",
            ): """
                SELECT operation_name AS operation, coalesce(sum(request_count), 0) AS value
                FROM usage_daily_aggregate
                GROUP BY operation_name
                ORDER BY value DESC, operation_name
            """,
            (
                "usage.request.total",
                "access_class",
            ): """
                SELECT access_class, coalesce(sum(request_count), 0) AS value
                FROM usage_daily_aggregate
                GROUP BY access_class
                ORDER BY access_class
            """,
            (
                "usage.request.total",
                "outcome",
            ): """
                SELECT outcome, coalesce(sum(request_count), 0) AS value
                FROM usage_daily_aggregate
                GROUP BY outcome
                ORDER BY outcome
            """,
            (
                "usage.request.total",
                "actor",
            ): """
                SELECT actor_key AS actor, coalesce(sum(request_count), 0) AS value
                FROM usage_daily_aggregate
                GROUP BY actor_key
                ORDER BY value DESC, actor
            """,
            (
                "usage.entity.explicit_access",
                "entity_id",
            ): """
                SELECT explicit_entity_id::text AS entity_id, count(*) AS value
                FROM consumer_request_event
                WHERE explicit_entity_id IS NOT NULL
                GROUP BY explicit_entity_id
                ORDER BY value DESC, entity_id
            """,
            (
                "ops.request.latency.avg_ms",
                "operation",
            ): """
                SELECT operation_name AS operation,
                       CASE WHEN sum(request_count) = 0 THEN NULL
                            ELSE sum(duration_ms_sum) / sum(request_count) END AS value
                FROM usage_daily_aggregate
                GROUP BY operation_name
                ORDER BY value DESC NULLS LAST, operation_name
            """,
        }
        sql = queries.get((metric_id, group_by))
        if sql is None:
            raise ValidationFailedError(
                "Unsupported breakdown",
                details={"metric_id": metric_id, "group_by": group_by},
            )
        return sql, {}

    def _timeseries_points(
        self, metric_id: str, start: datetime, end: datetime
    ) -> list[StatisticsTimeseriesPoint]:
        sql_by_metric = {
            "knowledge.entity.created": """
                SELECT date_trunc('day', created_at AT TIME ZONE 'UTC') AS bucket_start,
                       count(*) AS value
                FROM entity
                WHERE created_at >= :start AND created_at < :end
                GROUP BY 1
                ORDER BY 1
            """,
            "knowledge.statement.created": """
                SELECT date_trunc('day', created_at AT TIME ZONE 'UTC') AS bucket_start,
                       count(*) AS value
                FROM statement
                WHERE created_at >= :start AND created_at < :end
                GROUP BY 1
                ORDER BY 1
            """,
            "knowledge.learning.assessment.recorded": """
                SELECT date_trunc('day', recorded_at AT TIME ZONE 'UTC') AS bucket_start,
                       count(*) AS value
                FROM learning_assessment
                WHERE recorded_at >= :start AND recorded_at < :end
                GROUP BY 1
                ORDER BY 1
            """,
            "usage.request.count": """
                SELECT day::timestamp AT TIME ZONE 'UTC' AS bucket_start,
                       coalesce(sum(request_count), 0) AS value
                FROM usage_daily_aggregate
                WHERE day >= (:start AT TIME ZONE 'UTC')::date
                  AND day < (:end AT TIME ZONE 'UTC')::date
                GROUP BY day
                ORDER BY day
            """,
        }
        sql = sql_by_metric[metric_id]
        rows = self._session.execute(text(sql), {"start": start, "end": end}).mappings().all()
        points: list[StatisticsTimeseriesPoint] = []
        for row in rows:
            bucket = row["bucket_start"]
            if isinstance(bucket, datetime) and bucket.tzinfo is None:
                bucket = bucket.replace(tzinfo=UTC)
            points.append(
                StatisticsTimeseriesPoint(bucket_start=bucket, value=int(row["value"]))
            )
        return points
