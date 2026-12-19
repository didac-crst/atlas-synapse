"""Statistics Service request/response schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StatisticsReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_key: str = Field(min_length=1)


class GetStatisticsRequest(StatisticsReadRequest):
    metric_ids: list[str] | None = None
    domain: Literal["knowledge", "usage", "operational"] | None = None


class GetStatisticsBreakdownRequest(StatisticsReadRequest):
    metric_id: str = Field(min_length=1)
    group_by: str | None = None
    filters: dict[str, Any] = Field(default_factory=dict)


class GetStatisticsTimeseriesRequest(StatisticsReadRequest):
    metric_id: str = Field(min_length=1)
    start: datetime | date | None = None
    end: datetime | date | None = None
    bucket: Literal["day"] = "day"


class MetricDefinitionView(BaseModel):
    metric_id: str
    domain: Literal["knowledge", "usage", "operational"]
    definition: str
    record_kind: Literal["logical", "physical", "event", "operational"]
    state_kind: Literal["current", "historical_event", "historical_state_unsupported"]
    filters: list[str]
    grouping_dimensions: list[str]
    time_semantics: str
    authorization_scope: str
    freshness: str
    definition_version: str = "v1"


class StatisticValueView(BaseModel):
    metric_id: str
    value: float | int | None
    as_of: datetime
    freshness: str
    definition_version: str = "v1"
    filters: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None


class StatisticsBreakdownRow(BaseModel):
    key: dict[str, Any]
    value: float | int


class StatisticsBreakdownView(BaseModel):
    metric_id: str
    as_of: datetime
    freshness: str
    definition_version: str = "v1"
    group_by: str
    rows: list[StatisticsBreakdownRow]
    notes: str | None = None


class StatisticsTimeseriesPoint(BaseModel):
    bucket_start: datetime
    value: float | int


class StatisticsTimeseriesView(BaseModel):
    metric_id: str
    as_of: datetime
    freshness: str
    definition_version: str = "v1"
    bucket: Literal["day"] = "day"
    timezone: Literal["UTC"] = "UTC"
    points: list[StatisticsTimeseriesPoint]
    notes: str | None = None


class StatisticsCatalogueView(BaseModel):
    metrics: list[MetricDefinitionView]
