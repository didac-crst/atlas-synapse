"""Normalize TimeEvent occurrence bounds (half-open) by precision."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.enums import TimeEventPrecision


@dataclass(frozen=True)
class OccurrenceBounds:
    precision: TimeEventPrecision
    start_at: datetime
    end_at: datetime

    @property
    def occurrence_literal(self) -> str:
        """PostgreSQL tstzrange literal [start, end)."""
        return (
            f"[{self.start_at.isoformat()}, {self.end_at.isoformat()})"
        )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _zone(timezone: str | None) -> ZoneInfo | None:
    if timezone is None or timezone == "":
        return None
    try:
        return ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValidationFailedError(
            "Unknown IANA timezone",
            details={"timezone": timezone},
        ) from exc


def _civil_midnight(year: int, month: int, day: int, zone: ZoneInfo | None) -> datetime:
    """Return the UTC instant of local civil midnight.

    When timezone is omitted, the civil calendar is UTC. UTC storage of the
    resulting instants does not by itself preserve a named local civil day.
    """
    if zone is None:
        return datetime(year, month, day, tzinfo=UTC)
    local = datetime(year, month, day, tzinfo=zone)
    return local.astimezone(UTC)


def normalize_occurrence(
    *,
    precision: TimeEventPrecision | str,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    year: int | None = None,
    month: int | None = None,
    day: int | None = None,
    timezone: str | None = None,
) -> OccurrenceBounds:
    prec = TimeEventPrecision(precision)
    zone = _zone(timezone)
    if prec == TimeEventPrecision.DATETIME and zone is not None:
        raise ValidationFailedError(
            "timezone applies only to year, month, and day precision",
            details={"precision": prec.value, "timezone": timezone},
        )
    if prec == TimeEventPrecision.YEAR:
        if year is None:
            raise ValidationFailedError(
                "year precision requires year",
                details={"precision": prec.value},
            )
        start = _civil_midnight(year, 1, 1, zone)
        end = _civil_midnight(year + 1, 1, 1, zone)
    elif prec == TimeEventPrecision.MONTH:
        if year is None or month is None:
            raise ValidationFailedError(
                "month precision requires year and month",
                details={"precision": prec.value},
            )
        if not 1 <= month <= 12:
            raise ValidationFailedError("month must be 1..12", details={"month": month})
        start = _civil_midnight(year, month, 1, zone)
        if month == 12:
            end = _civil_midnight(year + 1, 1, 1, zone)
        else:
            end = _civil_midnight(year, month + 1, 1, zone)
    elif prec == TimeEventPrecision.DAY:
        if year is None or month is None or day is None:
            raise ValidationFailedError(
                "day precision requires year, month, and day",
                details={"precision": prec.value},
            )
        start = _civil_midnight(year, month, day, zone)
        next_day = datetime(year, month, day) + timedelta(days=1)
        end = _civil_midnight(next_day.year, next_day.month, next_day.day, zone)
    elif prec == TimeEventPrecision.DATETIME:
        if start_at is None or end_at is None:
            raise ValidationFailedError(
                "datetime precision requires start_at and end_at",
                details={"precision": prec.value},
            )
        start = _as_utc(start_at)
        end = _as_utc(end_at)
    else:  # pragma: no cover
        raise ValidationFailedError("Unknown precision", details={"precision": str(precision)})

    if not start < end:
        raise ValidationFailedError(
            "TimeEvent bounds must be half-open with start_at < end_at",
            details={"start_at": start.isoformat(), "end_at": end.isoformat()},
        )
    return OccurrenceBounds(precision=prec, start_at=start, end_at=end)
