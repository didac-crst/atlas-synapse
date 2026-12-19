"""Actor application service."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.exceptions import (
    InvalidStateTransitionError,
    UnauthorizedOperationError,
    UnknownEntityError,
)
from semantic_memory.models import Actor, ActorStatus, ActorType
from semantic_memory.models.capabilities import (
    STATISTICS_READER_CAPABILITIES,
    Capability,
)
from semantic_memory.repositories.actors import ActorRepository
from semantic_memory.schemas.actors import ActorEnsureRequest, ActorResponse


class ActorService:
    def __init__(self, session: Session, settings: Settings | None = None) -> None:
        self._session = session
        self._actors = ActorRepository(session)
        self._settings = settings or get_settings()

    def get(self, actor_id: uuid.UUID) -> ActorResponse:
        actor = self._actors.get(actor_id)
        if actor is None:
            raise UnknownEntityError(
                f"Actor {actor_id} was not found",
                details={"actor_id": str(actor_id)},
            )
        return self._to_response(actor)

    def find_by_key(self, key: str) -> ActorResponse | None:
        actor = self._actors.find_by_key(key)
        return None if actor is None else self._to_response(actor)

    def ensure(self, request: ActorEnsureRequest) -> ActorResponse:
        """Create or return an actor using the configured safe capability set.

        Callers cannot grant ``admin``. Capability grants always come from
        settings. Existing actors are not mutated except for configured
        statistics grants; other mismatches conflict.
        """
        requested_caps = [str(item) for item in request.capabilities]
        if Capability.ADMIN.value in requested_caps:
            raise UnauthorizedOperationError(
                "Callers cannot grant the admin capability",
                details={"actor_key": request.key},
            )

        default_caps = list(self._settings.default_actor_capabilities)
        if Capability.ADMIN.value in default_caps:
            raise UnauthorizedOperationError(
                "Configured default actor capabilities must not include admin",
                details={"actor_key": request.key},
            )

        existing = self._actors.find_by_key(request.key)
        if existing is not None:
            existing_caps = sorted(str(item) for item in existing.capabilities)
            if existing.status != request.status.value:
                raise InvalidStateTransitionError(
                    "Existing actor status conflicts with ensure request",
                    details={
                        "actor_key": request.key,
                        "existing_status": existing.status,
                        "requested_status": request.status.value,
                    },
                )
            if requested_caps:
                granted = (
                    {cap.value for cap in STATISTICS_READER_CAPABILITIES}
                    if request.key in self._settings.statistics_grant_actor_keys
                    else set()
                )
                allowed = {
                    tuple(sorted(requested_caps)),
                    tuple(sorted(set(requested_caps) | granted)),
                }
                if tuple(existing_caps) not in allowed:
                    raise InvalidStateTransitionError(
                        "Existing actor capabilities conflict with ensure request",
                        details={
                            "actor_key": request.key,
                            "existing_capabilities": existing_caps,
                            "requested_capabilities": sorted(requested_caps),
                        },
                    )
            self.apply_configured_statistics_grants(request.key)
            refreshed = self._actors.find_by_key(request.key)
            assert refreshed is not None
            return self._to_response(refreshed)

        if requested_caps and sorted(requested_caps) != sorted(default_caps):
            raise InvalidStateTransitionError(
                "Requested capabilities conflict with configured defaults",
                details={
                    "actor_key": request.key,
                    "requested_capabilities": sorted(requested_caps),
                    "configured_capabilities": sorted(default_caps),
                },
            )

        actor = self._actors.create(
            key=request.key,
            actor_type=request.actor_type,
            status=request.status,
            capabilities=default_caps,
        )
        self.apply_configured_statistics_grants(request.key)
        refreshed = self._actors.find_by_key(request.key)
        assert refreshed is not None
        return self._to_response(refreshed)

    def union_capabilities(self, actor_key: str, capabilities: list[str]) -> Actor:
        """Add capabilities to an existing actor. Never grants admin."""
        if Capability.ADMIN.value in capabilities:
            raise UnauthorizedOperationError(
                "Callers cannot grant the admin capability",
                details={"actor_key": actor_key},
            )
        actor = self.require_active_actor(actor_key)
        current = [str(item) for item in actor.capabilities]
        merged = list(current)
        for capability in capabilities:
            if capability not in merged:
                merged.append(capability)
        if merged != current:
            self._actors.replace_capabilities(actor, merged)
        return actor

    def apply_configured_statistics_grants(self, actor_key: str | None = None) -> list[str]:
        """Grant dedicated statistics capabilities to configured actor keys."""
        keys = (
            [actor_key]
            if actor_key is not None
            else list(self._settings.statistics_grant_actor_keys)
        )
        granted: list[str] = []
        wanted = [cap.value for cap in STATISTICS_READER_CAPABILITIES]
        for key in keys:
            if key not in self._settings.statistics_grant_actor_keys:
                continue
            actor = self._actors.find_by_key(key)
            if actor is None or actor.status != ActorStatus.ACTIVE.value:
                continue
            self.union_capabilities(key, wanted)
            granted.append(key)
        return granted

    def require_active_actor(self, actor_key: str) -> Actor:
        actor = self._actors.find_by_key(actor_key)
        if actor is None:
            raise UnauthorizedOperationError(
                f"Unknown actor '{actor_key}'",
                details={"actor_key": actor_key},
            )
        if actor.status != ActorStatus.ACTIVE.value:
            raise UnauthorizedOperationError(
                f"Actor '{actor_key}' is disabled",
                details={"actor_key": actor_key, "status": actor.status},
            )
        return actor

    def require_capability(self, actor: Actor, capability: Capability | str) -> None:
        required = str(capability)
        caps = {str(item) for item in actor.capabilities}
        if Capability.ADMIN.value in caps or required in caps:
            return
        raise UnauthorizedOperationError(
            f"Actor '{actor.name}' lacks capability '{required}'",
            details={
                "actor_key": actor.name,
                "required_capability": required,
                "capabilities": sorted(caps),
            },
        )

    def has_capability(self, actor: Actor, capability: Capability | str) -> bool:
        required = str(capability)
        caps = {str(item) for item in actor.capabilities}
        return Capability.ADMIN.value in caps or required in caps

    def require_any_capability(self, actor: Actor, capabilities: list[Capability | str]) -> None:
        if any(self.has_capability(actor, capability) for capability in capabilities):
            return
        raise UnauthorizedOperationError(
            f"Actor '{actor.name}' lacks a required statistics capability",
            details={
                "actor_key": actor.name,
                "required_any": [str(item) for item in capabilities],
                "capabilities": sorted(str(item) for item in actor.capabilities),
            },
        )

    @staticmethod
    def _to_response(actor: Actor) -> ActorResponse:
        return ActorResponse(
            id=actor.id,
            key=actor.name,
            actor_type=ActorType(actor.actor_type),
            status=ActorStatus(actor.status),
            capabilities=[str(item) for item in actor.capabilities],
            created_at=actor.created_at,
            updated_at=actor.updated_at,
        )
