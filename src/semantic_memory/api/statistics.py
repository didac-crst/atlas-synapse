"""HTTP API for the Statistics Service."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from semantic_memory.db import get_db_session
from semantic_memory.schemas.statistics import (
    GetStatisticsBreakdownRequest,
    GetStatisticsRequest,
    GetStatisticsTimeseriesRequest,
    StatisticsBreakdownView,
    StatisticsCatalogueView,
    StatisticsTimeseriesView,
)
from semantic_memory.services.statistics import StatisticsService

router = APIRouter(prefix="/v1/statistics", tags=["statistics"])
DbSession = Annotated[Session, Depends(get_db_session)]


@router.post("", response_model=list[dict[str, Any]])
def get_statistics(request: GetStatisticsRequest, session: DbSession) -> list[dict[str, Any]]:
    return [
        item.model_dump(mode="json")
        for item in StatisticsService(session).get_statistics(request)
    ]


@router.post("/breakdown", response_model=StatisticsBreakdownView)
def get_statistics_breakdown(
    request: GetStatisticsBreakdownRequest, session: DbSession
) -> StatisticsBreakdownView:
    return StatisticsService(session).get_breakdown(request)


@router.post("/timeseries", response_model=StatisticsTimeseriesView)
def get_statistics_timeseries(
    request: GetStatisticsTimeseriesRequest, session: DbSession
) -> StatisticsTimeseriesView:
    return StatisticsService(session).get_timeseries(request)


@router.post("/catalogue", response_model=StatisticsCatalogueView)
def get_statistics_catalogue(
    request: GetStatisticsRequest, session: DbSession
) -> StatisticsCatalogueView:
    return StatisticsService(session).catalogue(request.actor_key)
