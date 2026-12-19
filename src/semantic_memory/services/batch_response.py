"""Project assert_batch results for transport size safety.

Separates transaction outcome from response representation: a succeeded
commit stays succeeded even when the delivered body must be compacted or
bounded for the MCP tunnel budget.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from semantic_memory.schemas.batches import (
    AssertBatchResponse,
    BatchIdMapping,
    BatchItemOutcome,
    BatchItemResult,
    BatchResponseMode,
    BatchResultSummary,
)

# OpenAI Secure MCP Tunnel hard limit (bytes). Internal budget must stay below.
TUNNEL_HARD_LIMIT_BYTES = 10 * 1024 * 1024
# Default internal serialized JSON budget before MCP dual encoding (~2×).
DEFAULT_RESPONSE_BUDGET_BYTES = 8 * 1024 * 1024
# Stdio MCP wraps the same JSON as text + structuredContent.
MCP_WIRE_MULTIPLIER = 2
# When even compact exceeds budget, keep a bounded number of failure details.
MAX_BOUNDED_FAILURE_ITEMS = 25


def mcp_wire_bytes(payload: dict[str, Any]) -> int:
    """Estimate MCP tools/call result size (text + structuredContent)."""
    raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    return len(raw) * MCP_WIRE_MULTIPLIER


def _item_entity_id(item: BatchItemResult) -> uuid.UUID | None:
    if item.entity is None or item.entity.entity is None:
        return None
    return item.entity.entity.id


def _item_statement_id(item: BatchItemResult) -> uuid.UUID | None:
    if item.statement is not None and item.statement.statement is not None:
        return item.statement.statement.id
    if item.statement_ref is not None:
        return item.statement_ref.id
    return None


def summarize(response: AssertBatchResponse) -> BatchResultSummary:
    """Summarize batch outcomes.

    Compact / prepare-commit bridge responses often strip success bodies but
    retain ``entity_ids`` / ``statement_ids``. Prefer those maps when present so
    MCP/HTTP compact contracts stay accurate.
    """
    if response.entity_ids or response.statement_ids:
        entities_created = sum(
            1 for m in response.entity_ids if m.outcome == BatchItemOutcome.CREATED
        )
        entities_reused = sum(
            1 for m in response.entity_ids if m.outcome == BatchItemOutcome.REUSED
        )
        statements_created = sum(
            1 for m in response.statement_ids if m.outcome == BatchItemOutcome.CREATED
        )
        statements_reused = sum(
            1 for m in response.statement_ids if m.outcome == BatchItemOutcome.REUSED
        )
        item_count = (
            len(response.entity_ids)
            + len(response.statement_ids)
            + len(response.rejected)
            + len(response.ambiguous)
            + len(response.ontology_required)
        )
    else:
        entities_created = sum(1 for i in response.created if i.entity is not None)
        entities_reused = sum(1 for i in response.reused if i.entity is not None)
        statements_created = sum(
            1
            for i in response.created
            if i.statement is not None or i.statement_ref is not None
        )
        statements_reused = sum(
            1
            for i in response.reused
            if i.statement is not None or i.statement_ref is not None
        )
        item_count = (
            len(response.created)
            + len(response.reused)
            + len(response.rejected)
            + len(response.ambiguous)
            + len(response.ontology_required)
        )
    return BatchResultSummary(
        entities_created=entities_created,
        entities_reused=entities_reused,
        statements_created=statements_created,
        statements_reused=statements_reused,
        rejected=len(response.rejected),
        ambiguous=len(response.ambiguous),
        ontology_required=len(response.ontology_required),
        item_count=item_count,
    )


def _id_maps(response: AssertBatchResponse) -> tuple[list[BatchIdMapping], list[BatchIdMapping]]:
    entity_ids: list[BatchIdMapping] = []
    statement_ids: list[BatchIdMapping] = []
    for item in [*response.created, *response.reused]:
        eid = _item_entity_id(item)
        if eid is not None:
            entity_ids.append(
                BatchIdMapping(
                    client_item_id=item.client_item_id,
                    id=eid,
                    outcome=item.outcome,
                )
            )
        sid = _item_statement_id(item)
        if sid is not None:
            statement_ids.append(
                BatchIdMapping(
                    client_item_id=item.client_item_id,
                    id=sid,
                    outcome=item.outcome,
                )
            )
    return entity_ids, statement_ids


def _retrieval_hints(response: AssertBatchResponse) -> dict[str, Any]:
    # Preserve engine / plan_id hints from prepare/commit bridge responses.
    hints = {
        "batch_id": str(response.batch_id),
        "request_id": str(response.request_id),
        "note": (
            "If the transport dropped a successful response, retry the same "
            "idempotency_key+payload for execute commits (replay). Dry-runs do "
            "not persist knowledge; re-submit the original client_item_id payload."
        ),
    }
    for key, value in (response.retrieval or {}).items():
        if key not in hints and value is not None:
            hints[key] = value
    return hints


def project_compact(
    response: AssertBatchResponse,
    *,
    include_id_maps: bool = True,
    max_failures: int | None = None,
) -> AssertBatchResponse:
    """Counts + optional id maps + failure details; strip success object bodies."""
    if not include_id_maps:
        entity_ids, statement_ids = [], []
    elif response.entity_ids or response.statement_ids:
        # Bridge / callers may already supply maps without hydrating FULL bodies.
        entity_ids, statement_ids = list(response.entity_ids), list(response.statement_ids)
    else:
        entity_ids, statement_ids = _id_maps(response)
    failures = [*response.rejected, *response.ambiguous, *response.ontology_required]
    truncated = False
    if max_failures is not None and len(failures) > max_failures:
        failures = failures[:max_failures]
        truncated = True
    rejected = [i for i in failures if i.outcome == BatchItemOutcome.REJECTED]
    ambiguous = [i for i in failures if i.outcome == BatchItemOutcome.AMBIGUOUS]
    ontology_required = [
        i for i in failures if i.outcome == BatchItemOutcome.ONTOLOGY_REQUIRED
    ]
    return response.model_copy(
        update={
            "created": [],
            "reused": [],
            "rejected": rejected,
            "ambiguous": ambiguous,
            "ontology_required": ontology_required,
            "response_mode": BatchResponseMode.COMPACT,
            "summary": summarize(response),
            "entity_ids": entity_ids,
            "statement_ids": statement_ids,
            "identifiers_provisional": bool(response.dry_run)
            or response.would_persist is False,
            "response_truncated": truncated or response.response_truncated,
            "retrieval": _retrieval_hints(response),
        }
    )


def project_bounded(response: AssertBatchResponse) -> AssertBatchResponse:
    """Last-resort body when even compact exceeds the budget."""
    compact = project_compact(
        response,
        include_id_maps=False,
        max_failures=MAX_BOUNDED_FAILURE_ITEMS,
    )
    return compact.model_copy(
        update={
            "response_truncated": True,
            "retrieval": {
                **compact.retrieval,
                "bounded": True,
                "id_maps_omitted": True,
                "failure_items_capped_at": MAX_BOUNDED_FAILURE_ITEMS,
            },
        }
    )


def apply_response_mode(
    response: AssertBatchResponse,
    *,
    requested_mode: BatchResponseMode,
    budget_bytes: int = DEFAULT_RESPONSE_BUDGET_BYTES,
) -> AssertBatchResponse:
    """Apply requested projection, then enforce the serialized-size budget.

    Never changes ``status`` based on size. Order:
    1. Build requested projection (full or compact).
    2. If over budget and full → compact.
    3. If still over budget → bounded compact (no id maps, capped failures).
    """
    provisional = bool(response.dry_run) or response.would_persist is False
    base = response.model_copy(
        update={
            "response_mode": requested_mode,
            "summary": summarize(response),
            "identifiers_provisional": provisional,
            "retrieval": _retrieval_hints(response),
            "response_budget_bytes": budget_bytes,
        }
    )
    if requested_mode == BatchResponseMode.COMPACT:
        projected = project_compact(base)
    else:
        entity_ids, statement_ids = _id_maps(base)
        projected = base.model_copy(
            update={
                "entity_ids": entity_ids,
                "statement_ids": statement_ids,
                "response_mode": BatchResponseMode.FULL,
            }
        )

    wire = mcp_wire_bytes(projected.model_dump(mode="json"))
    if wire <= budget_bytes:
        return projected.model_copy(update={"response_bytes": wire})

    if projected.response_mode == BatchResponseMode.FULL:
        projected = project_compact(base)
        wire = mcp_wire_bytes(projected.model_dump(mode="json"))
        if wire <= budget_bytes:
            return projected.model_copy(
                update={
                    "response_bytes": wire,
                    "response_truncated": True,
                    "retrieval": {
                        **projected.retrieval,
                        "auto_downgraded_from": BatchResponseMode.FULL.value,
                        "reason": "response_exceeded_budget",
                    },
                }
            )

    bounded = project_bounded(base)
    wire = mcp_wire_bytes(bounded.model_dump(mode="json"))
    return bounded.model_copy(
        update={
            "response_bytes": wire,
            "response_truncated": True,
            "retrieval": {
                **bounded.retrieval,
                "auto_downgraded_from": requested_mode.value,
                "reason": "response_exceeded_budget",
            },
        }
    )
