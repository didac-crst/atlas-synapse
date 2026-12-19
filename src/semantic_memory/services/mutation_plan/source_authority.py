"""B7 source authority helpers.

Four distinct dimensions (do not conflate):

1. Proposition — what the statement says
2. Evidence — what supports it (``StatementEvidence``)
3. Authority — which source exclusively manages *this* assertion
4. Permission — which authenticated actor may act for that source

Evidence ≠ authority. Claimed authority ≠ authenticated permission.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.models import Statement
from semantic_memory.models.enums import StatementStatus
from semantic_memory.models.provenance import Source
from semantic_memory.repositories.provenance import ProvenanceRepository

AUTHORITY_META_KEY = "source_authority"
AUTHORITY_KIND_EXCLUSIVE = "exclusive"
# Optional Source.metadata_json allow-list beyond created_by_actor_id.
SOURCE_AUTHORIZED_ACTORS_KEY = "authorized_actor_ids"


@dataclass(frozen=True)
class SourceAuthority:
    managing_source_id: uuid.UUID
    kind: str


@dataclass(frozen=True)
class AuthorityCheckResult:
    ok: bool
    error_code: str | None = None
    message: str | None = None
    details: dict[str, Any] | None = None


def read_source_authority(statement: Statement) -> SourceAuthority | None:
    meta = statement.metadata_json or {}
    raw = meta.get(AUTHORITY_META_KEY)
    if not isinstance(raw, dict):
        return None
    managing = raw.get("managing_source_id")
    if managing is None:
        return None
    kind = str(raw.get("kind") or AUTHORITY_KIND_EXCLUSIVE)
    try:
        return SourceAuthority(
            managing_source_id=uuid.UUID(str(managing)),
            kind=kind,
        )
    except (ValueError, TypeError):
        return None


def authority_metadata(
    *, managing_source_id: uuid.UUID, kind: str = AUTHORITY_KIND_EXCLUSIVE
) -> dict[str, Any]:
    return {
        AUTHORITY_META_KEY: {
            "managing_source_id": str(managing_source_id),
            "kind": kind,
        }
    }


def merge_authority_into_metadata(
    metadata: dict[str, Any] | None,
    *,
    managing_source_id: uuid.UUID,
    kind: str = AUTHORITY_KIND_EXCLUSIVE,
) -> dict[str, Any]:
    merged = dict(metadata or {})
    merged.update(authority_metadata(managing_source_id=managing_source_id, kind=kind))
    return merged


def strip_authority_from_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Remove assertion ownership claims from ordinary metadata updates."""
    merged = dict(metadata or {})
    merged.pop(AUTHORITY_META_KEY, None)
    return merged


def authority_fingerprint(statement: Statement) -> dict[str, Any] | None:
    auth = read_source_authority(statement)
    if auth is None:
        return None
    return {
        "managing_source_id": str(auth.managing_source_id),
        "kind": auth.kind,
    }


def source_permission_fingerprint(source: Source) -> dict[str, Any]:
    meta = source.metadata_json or {}
    authorized = meta.get(SOURCE_AUTHORIZED_ACTORS_KEY) or []
    if not isinstance(authorized, list):
        authorized = []
    return {
        "created_by_actor_id": str(source.created_by_actor_id),
        "authorized_actor_ids": sorted(str(item) for item in authorized),
    }


def actor_may_manage_source(
    session: Session,
    *,
    actor_id: uuid.UUID,
    source_id: uuid.UUID,
) -> AuthorityCheckResult:
    """Authenticated permission to manage a source — not self-declared metadata.

    Permission modes:

    - **Default** (no ``authorized_actor_ids`` key): only ``created_by_actor_id``.
    - **Explicit allow-list** (key present): *only* listed actor ids. The creator
      retains access only if still listed — so creator privilege is revocable.
    """
    source = ProvenanceRepository(session).get_source(source_id)
    if source is None:
        return AuthorityCheckResult(
            ok=False,
            error_code="UNKNOWN_SOURCE",
            message="Unknown source for authority grant",
            details={"source_id": str(source_id)},
        )
    meta = source.metadata_json or {}
    if SOURCE_AUTHORIZED_ACTORS_KEY in meta:
        authorized = meta.get(SOURCE_AUTHORIZED_ACTORS_KEY) or []
        if not isinstance(authorized, list):
            authorized = []
        if str(actor_id) in {str(item) for item in authorized}:
            return AuthorityCheckResult(ok=True)
    elif source.created_by_actor_id == actor_id:
        return AuthorityCheckResult(ok=True)
    return AuthorityCheckResult(
        ok=False,
        error_code="SOURCE_PERMISSION_DENIED",
        message=(
            "Authenticated actor is not authorized to manage this source; "
            "supplying source_id or source_authority metadata does not grant permission"
        ),
        details={
            "source_id": str(source_id),
            "actor_id": str(actor_id),
            "created_by_actor_id": str(source.created_by_actor_id),
        },
    )


def sanitize_source_permission_metadata(
    session: Session,
    *,
    actor_id: uuid.UUID,
    source: Source | None,
    metadata: dict[str, Any],
    creating: bool,
) -> AuthorityCheckResult:
    """Block unauthorized edits to ``authorized_actor_ids``.

    - On create: creator may set the initial allow-list (must include themselves
      if non-empty, so they are not locked out immediately).
    - On update: only a currently authorized manager may change the allow-list.
    - Callers that must not touch the registry get the key stripped by returning
      ok with a cleaned metadata dict via ``details["metadata"]``.
    """
    cleaned = dict(metadata or {})
    if SOURCE_AUTHORIZED_ACTORS_KEY not in cleaned:
        return AuthorityCheckResult(ok=True, details={"metadata": cleaned})

    raw_list = cleaned.get(SOURCE_AUTHORIZED_ACTORS_KEY)
    if not isinstance(raw_list, list):
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_PERMISSION_INVALID",
            message="authorized_actor_ids must be a list of actor ids",
            details={},
        )
    normalized = [str(item) for item in raw_list]

    if creating:
        if normalized and str(actor_id) not in normalized:
            return AuthorityCheckResult(
                ok=False,
                error_code="SOURCE_PERMISSION_INVALID",
                message="Initial authorized_actor_ids must include the creating actor",
                details={},
            )
        cleaned[SOURCE_AUTHORIZED_ACTORS_KEY] = normalized
        return AuthorityCheckResult(ok=True, details={"metadata": cleaned})

    if source is None:
        return AuthorityCheckResult(
            ok=False,
            error_code="UNKNOWN_SOURCE",
            message="Cannot update source permissions without an existing source",
            details={},
        )
    allowed = actor_may_manage_source(session, actor_id=actor_id, source_id=source.id)
    if not allowed.ok:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_PERMISSION_DENIED",
            message=(
                "Cannot modify authorized_actor_ids without managing permission "
                "for this source"
            ),
            details=dict(allowed.details or {}),
        )
    cleaned[SOURCE_AUTHORIZED_ACTORS_KEY] = normalized
    return AuthorityCheckResult(ok=True, details={"metadata": cleaned})


def require_source_managed_path(
    statement: Statement,
    *,
    source_id: uuid.UUID | None,
) -> AuthorityCheckResult:
    """Ordinary supersede/retract must not bypass exclusive ownership on the original."""
    auth = read_source_authority(statement)
    if auth is None:
        return AuthorityCheckResult(ok=True)
    if auth.kind != AUTHORITY_KIND_EXCLUSIVE:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_AMBIGUOUS",
            message="Shared authority statements require explicit governance, not ordinary mutation",
            details={"statement_id": str(statement.id), "kind": auth.kind},
        )
    if source_id is None:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_REQUIRED",
            message=(
                "Statement is exclusively source-managed; ordinary supersede/retract "
                "without source_id is not permitted (cannot strip ownership via intent choice)"
            ),
            details={
                "statement_id": str(statement.id),
                "managing_source_id": str(auth.managing_source_id),
            },
        )
    if source_id != auth.managing_source_id:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_DENIED",
            message="source_id does not match the statement's managing source",
            details={
                "statement_id": str(statement.id),
                "source_id": str(source_id),
                "managing_source_id": str(auth.managing_source_id),
            },
        )
    return AuthorityCheckResult(ok=True)


def validate_authority_assignment(
    session: Session,
    *,
    actor_id: uuid.UUID,
    metadata: dict[str, Any] | None,
) -> AuthorityCheckResult:
    """Reject forged/unauthorized source_authority on statement create/update metadata."""
    if not metadata or AUTHORITY_META_KEY not in metadata:
        return AuthorityCheckResult(ok=True)
    raw = metadata.get(AUTHORITY_META_KEY)
    if not isinstance(raw, dict) or raw.get("managing_source_id") is None:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_INVALID",
            message="source_authority metadata is malformed",
            details={},
        )
    try:
        source_id = uuid.UUID(str(raw["managing_source_id"]))
    except (ValueError, TypeError):
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_INVALID",
            message="source_authority.managing_source_id is invalid",
            details={},
        )
    kind = str(raw.get("kind") or AUTHORITY_KIND_EXCLUSIVE)
    if kind != AUTHORITY_KIND_EXCLUSIVE:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_AMBIGUOUS",
            message="Only exclusive source_authority may be assigned at create/update",
            details={"kind": kind, "source_id": str(source_id)},
        )
    return actor_may_manage_source(session, actor_id=actor_id, source_id=source_id)


def check_source_may_supersede(
    session: Session,
    *,
    statement: Statement,
    source_id: uuid.UUID,
    actor_id: uuid.UUID | None = None,
) -> AuthorityCheckResult:
    """Prepare/commit gate for B7 source-managed supersession of *this* statement.

    Independent assertions on the same subject/predicate are **not** treated as
    shared ownership of this statement. Slot conflicts are enforced by cardinality
    / final-state prepare checks. Ambiguous authority on *this* row still blocks.
    """
    auth = read_source_authority(statement)
    if auth is None:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_MISSING",
            message=(
                "Statement is not exclusively source-managed; "
                "evidence or identity alone does not grant update authority"
            ),
            details={"statement_id": str(statement.id), "source_id": str(source_id)},
        )
    if auth.managing_source_id != source_id:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_DENIED",
            message="Source is not the managing authority for this assertion",
            details={
                "statement_id": str(statement.id),
                "source_id": str(source_id),
                "managing_source_id": str(auth.managing_source_id),
            },
        )
    if auth.kind != AUTHORITY_KIND_EXCLUSIVE:
        return AuthorityCheckResult(
            ok=False,
            error_code="SOURCE_AUTHORITY_AMBIGUOUS",
            message="Shared or non-exclusive authority on this statement cannot be updated",
            details={
                "statement_id": str(statement.id),
                "source_id": str(source_id),
                "kind": auth.kind,
            },
        )
    if statement.status != StatementStatus.ASSERTED.value:
        return AuthorityCheckResult(
            ok=False,
            error_code="INVALID_STATE_TRANSITION",
            message="Only asserted source-managed statements can be updated",
            details={"statement_id": str(statement.id), "status": statement.status},
        )
    if actor_id is not None:
        return actor_may_manage_source(session, actor_id=actor_id, source_id=source_id)
    return AuthorityCheckResult(ok=True)
