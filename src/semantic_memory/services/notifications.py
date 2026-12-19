"""Notification inbox service (ADR-013)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.exceptions import UnauthorizedOperationError, ValidationFailedError
from semantic_memory.models.enums import NotificationKind
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.models.notifications import Notification
from semantic_memory.schemas.notifications import (
    AcknowledgeNotificationsRequest,
    ListNotificationsRequest,
    NotificationView,
)
from semantic_memory.services.actors import ActorService


class NotificationService:
    def __init__(self, session: Session, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._actors = ActorService(session)

    def emit_for_plan(
        self,
        plan: ExecutionPlan,
        *,
        kind: NotificationKind,
        title: str,
        body: str | None = None,
    ) -> Notification:
        recipient_id = plan.recipient_actor_id or plan.actor_id
        row = Notification(
            recipient_actor_id=recipient_id,
            initiated_by_actor_id=plan.actor_id,
            kind=kind.value,
            title=title,
            body=body,
            plan_id=plan.id,
            payload_json={
                "plan_id": str(plan.id),
                "status": plan.status,
                "error_code": plan.error_code,
                "result": dict(plan.result_json or {}),
            },
        )
        self._session.add(row)
        self._session.flush()
        return row

    def list_for_actor(self, request: ListNotificationsRequest) -> list[NotificationView]:
        reader = self._actors.require_active_actor(request.actor_key)
        recipient_key = request.recipient_actor_key or request.actor_key
        recipient = self._actors.require_active_actor(recipient_key)
        self._authorize_inbox_read(reader_key=request.actor_key, recipient_key=recipient_key)

        stmt = (
            select(Notification)
            .where(Notification.recipient_actor_id == recipient.id)
            .order_by(Notification.created_at.desc())
            .limit(request.limit)
        )
        if request.unread_only:
            stmt = stmt.where(Notification.acknowledged_at.is_(None))
        rows = list(self._session.scalars(stmt))
        return [self._to_view(row) for row in rows]

    def acknowledge(self, request: AcknowledgeNotificationsRequest) -> int:
        from semantic_memory.services.dry_run import reject_unsupported_dry_run

        reject_unsupported_dry_run(request.dry_run, operation="acknowledge_notifications")
        actor = self._actors.require_active_actor(request.actor_key)
        now = datetime.now(UTC)
        count = 0
        for notification_id in request.notification_ids:
            row = self._session.get(Notification, notification_id)
            if row is None:
                raise ValidationFailedError(
                    "Unknown notification",
                    details={"notification_id": str(notification_id)},
                )
            recipient = self._actors.get(row.recipient_actor_id)
            self._authorize_inbox_read(
                reader_key=request.actor_key,
                recipient_key=recipient.key,
            )
            if row.acknowledged_at is not None:
                continue
            row.acknowledged_at = now
            row.acknowledged_by_actor_id = actor.id
            count += 1
        self._session.flush()
        return count

    def _authorize_inbox_read(self, *, reader_key: str, recipient_key: str) -> None:
        if reader_key == recipient_key:
            return
        delegates = {str(item) for item in self._settings.notification_inbox_delegate_keys}
        if reader_key in delegates:
            return
        raise UnauthorizedOperationError(
            "Not authorized to read this notification inbox",
            details={
                "reader_actor_key": reader_key,
                "recipient_actor_key": recipient_key,
            },
        )

    def _to_view(self, row: Notification) -> NotificationView:
        return NotificationView(
            notification_id=row.id,
            kind=NotificationKind(row.kind),
            title=row.title,
            body=row.body,
            plan_id=row.plan_id,
            recipient_actor_id=row.recipient_actor_id,
            initiated_by_actor_id=row.initiated_by_actor_id,
            acknowledged_by_actor_id=row.acknowledged_by_actor_id,
            acknowledged_at=row.acknowledged_at,
            payload=dict(row.payload_json or {}),
            created_at=row.created_at,
        )
