"""Normalize TimeEvent occurrence bounds (half-open) by precision."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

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


def normalize_occurrence(
    *,
    precision: TimeEventPrecision | str,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    year: int | None = None,
    month: int | None = None,
    day: int | None = None,
) -> OccurrenceBounds:
    prec = TimeEventPrecision(precision)
    if prec == TimeEventPrecision.YEAR:
        if year is None:
            raise ValidationFailedError(
                "year precision requires year",
                details={"precision": prec.value},
            )
        start = datetime(year, 1, 1, tzinfo=UTC)
        end = datetime(year + 1, 1, 1, tzinfo=UTC)
    elif prec == TimeEventPrecision.MONTH:
        if year is None or month is None:
            raise ValidationFailedError(
                "month precision requires year and month",
                details={"precision": prec.value},
            )
        if not 1 <= month <= 12:
            raise ValidationFailedError("month must be 1..12", details={"month": month})
        start = datetime(year, month, 1, tzinfo=UTC)
        if month == 12:
            end = datetime(year + 1, 1, 1, tzinfo=UTC)
        else:
            end = datetime(year, month + 1, 1, tzinfo=UTC)
    elif prec == TimeEventPrecision.DAY:
        if year is None or month is None or day is None:
            raise ValidationFailedError(
                "day precision requires year, month, and day",
                details={"precision": prec.value},
            )
        start = datetime(year, month, day, tzinfo=UTC)
        # next day via datetime arithmetic
        from datetime import timedelta

        end = start + timedelta(days=1)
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
