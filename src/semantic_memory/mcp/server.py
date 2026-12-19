"""MCP transport server (stdio) over thin tool adapters."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.db import configure_engine, get_session_factory
from semantic_memory.mcp.schema_utils import mcp_payload_schema
from semantic_memory.mcp.stdio import StdioMCPServer, ToolSpec
from semantic_memory.mcp.surfaces import (
    McpToolSurface,
    tool_visible,
)
from semantic_memory.mcp.tools import (
    EntityMCPTools,
    FeedbackMCPTools,
    LearningMCPTools,
    OntologyMCPTools,
    OperationsMCPTools,
    RetrievalMCPTools,
    StatementMCPTools,
    StatisticsMCPTools,
    TimeEventsMCPTools,
)
from semantic_memory.runtime_info import runtime_config
from semantic_memory.schemas.batches import AssertBatchRequest
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    DiscardPlanRequest,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.learning import (
    CloneLearningScopeRequest,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    GetCurriculumProgressRequest,
    GetLearningAssessmentRequest,
    GetLearningMasteryAsOfRequest,
    GetLearningScopeTreeRequest,
    ListLearningAssessmentsRequest,
    ListLearningEnrollmentsRequest,
    ListLearningItemsRequest,
    ListLearningScopesRequest,
    MigrateLearningEnrollmentRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.schemas.memory_quality import RepairSupersessionIntegrityRequest
from semantic_memory.schemas.notifications import (
    AcknowledgeNotificationsRequest,
    ListNotificationsRequest,
)
from semantic_memory.schemas.proposals import (
    ApplyProposalRequest,
    ProposeAliasRequest,
    ProposeClassParentRequest,
    ProposeClassRequest,
    ProposeConstraintRequest,
    ProposePredicateRequest,
)
from semantic_memory.schemas.statistics import (
    GetStatisticsBreakdownRequest,
    GetStatisticsRequest,
    GetStatisticsTimeseriesRequest,
)
from semantic_memory.schemas.retrieval import (
    QueryObservationsRequest,
    SearchStatementsRequest,
)
from semantic_memory.schemas.semantic_review import (
    AnswerSemanticClarificationRequest,
    ChallengeOntologyReviewRequest,
)
from semantic_memory.schemas.statements import (
    CorrectStatementRequest,
    RetractStatementRequest,
    SupersedeStatementRequest,
)
from semantic_memory.schemas.time_events import (
    DeleteTimeEventRequest,
    GetTimeEventRequest,
    ListTimeEventsRequest,
    UpsertTimeEventRequest,
)
from semantic_memory.schemas.write_clarifications import AnswerIdentityClarificationRequest

# Keep a stable full-registry tuple for diagnostics; aliases included.
REGISTERED_TOOL_NAMES: tuple[str, ...] = ()  # filled after build_all_mcp_tools defined

_PAYLOAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "payload": {"type": "object", "additionalProperties": True},
    },
    "required": ["payload"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class MCPServerInfo:
    """Describes the configured MCP transport and visible tool names."""

    transport: str
    ready: bool = True
    message: str = (
        "Stdio MCP transport; tools/list filtered by MCP_TOOL_SURFACE "
        "(agent|advanced|admin|all|option_b). Visibility is UX only — "
        "capabilities still apply."
    )
    tools: tuple[str, ...] = field(default_factory=tuple)
    tool_surface: str = "agent"

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> MCPServerInfo:
        cfg = settings or get_settings()
        tools = tuple(tool.name for tool in build_mcp_tools(settings=cfg))
        return cls(
            transport=cfg.mcp_transport,
            tools=tools,
            tool_surface=cfg.mcp_tool_surface,
        )


# Backward-compatible alias used by older imports/tests.
MCPPlaceholder = MCPServerInfo


@contextmanager
def _session() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def _call(operation: Any) -> dict[str, Any]:
    with _session() as session:
        result = operation(session)
        if not isinstance(result, dict):
            raise TypeError("MCP tool handlers must return a dict")
        return result


def _get_class(
    class_key: str | None = None,
    class_id: str | None = None,
    alias: str | None = None,
    namespace_key: str = "core",
) -> dict[str, Any]:
    return _call(
        lambda s: OntologyMCPTools(s).get_class(
            class_key=class_key,
            class_id=class_id,
            alias=alias,
            namespace_key=namespace_key,
        )
    )


def _get_predicate(
    predicate_key: str | None = None,
    predicate_id: str | None = None,
    alias: str | None = None,
    namespace_key: str = "core",
) -> dict[str, Any]:
    return _call(
        lambda s: OntologyMCPTools(s).get_predicate(
            predicate_key=predicate_key,
            predicate_id=predicate_id,
            alias=alias,
            namespace_key=namespace_key,
        )
    )


def _get_ontology_context(
    class_key: str | None = None,
    class_id: str | None = None,
    alias: str | None = None,
    namespace_key: str = "core",
) -> dict[str, Any]:
    return _call(
        lambda s: OntologyMCPTools(s).get_ontology_context(
            class_key=class_key,
            class_id=class_id,
            alias=alias,
            namespace_key=namespace_key,
        )
    )


def _payload_tool(
    name: str,
    description: str,
    call: Any,
    *,
    request_model: type[Any] | None = None,
    surface: McpToolSurface = McpToolSurface.ADVANCED,
) -> ToolSpec:
    def handler(*, payload: dict[str, Any]) -> dict[str, Any]:
        with _session() as session:
            result = call(session, payload)
            if not isinstance(result, dict):
                raise TypeError("MCP tool handlers must return a dict")
            return result

    return ToolSpec(
        name=name,
        description=description,
        handler=handler,
        input_schema=(
            mcp_payload_schema(request_model) if request_model is not None else _PAYLOAD_SCHEMA
        ),
        surface=surface,
    )


def build_all_mcp_tools() -> list[ToolSpec]:
    """Full MCP registry with surface tags (unfiltered)."""
    get_proposal_handler = lambda proposal_id: _call(  # noqa: E731
        lambda s: OntologyMCPTools(s).get_proposal(proposal_id)
    )
    get_proposal_schema = {
        "type": "object",
        "properties": {"proposal_id": {"type": "string"}},
        "required": ["proposal_id"],
    }
    return [
        ToolSpec(
            name="get_runtime_config",
            description=(
                "Return non-secret AtlasSynapse runtime config for deploy parity checks "
                "(semantic_review_mode, version, model thresholds, mcp_tool_surface)."
            ),
            handler=lambda: runtime_config(),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "create_entity",
            "Create a typed knowledge entity. Set dry_run=true to preview "
            "MATCH/CREATE/CLARIFY without persisting.",
            lambda session, payload: EntityMCPTools(session).create_entity(payload),
            surface=McpToolSurface.ADVANCED,
        ),
        ToolSpec(
            name="get_entity",
            description="Fetch an entity by id.",
            handler=lambda entity_id: _call(lambda s: EntityMCPTools(s).get_entity(entity_id)),
            input_schema={
                "type": "object",
                "properties": {"entity_id": {"type": "string"}},
                "required": ["entity_id"],
            },
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "search_entities",
            "Search entities with ranking signals. Prefer search_memory for agent reads.",
            lambda session, payload: RetrievalMCPTools(session).search_entities(payload),
            surface=McpToolSurface.ADVANCED,
        ),
        ToolSpec(
            name="get_entity_neighborhood",
            description=(
                "List neighboring entities (implementation-shaped). Prefer "
                "get_relevant_context for ordinary agent reads."
            ),
            handler=lambda entity_id, limit=50: _call(
                lambda s: RetrievalMCPTools(s).get_entity_neighborhood(entity_id, limit=limit)
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "entity_id": {"type": "string"},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["entity_id"],
            },
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "merge_entity",
            "Explicitly merge two entities. Copies source names/aliases onto the "
            "target so future create/search by those names reuse the survivor.",
            lambda session, payload: EntityMCPTools(session).merge_entity(payload),
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "add_entity_alias",
            "Add an alternate name/alias to an existing active entity "
            "(e.g. add 'Didac' to 'Didac Cristobal').",
            lambda session, payload: EntityMCPTools(session).add_entity_alias(payload),
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "assert_statement",
            "Store a fact. Pass subject_entity_id/object_entity_id when known, or "
            "subject/object EntityInput (canonical_name + class_key) and let the server "
            "MATCH/CREATE/CLARIFY. Prefer return_mode=standard (default) so the response "
            "describes the state transition. Set dry_run=true to preview.",
            lambda session, payload: StatementMCPTools(session).assert_statement(payload),
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="get_statement",
            description="Fetch a statement by id. Prefer mutation return_mode=standard.",
            handler=lambda statement_id: _call(
                lambda s: StatementMCPTools(s).get_statement(statement_id)
            ),
            input_schema={
                "type": "object",
                "properties": {"statement_id": {"type": "string"}},
                "required": ["statement_id"],
            },
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "search_statements",
            "Search statements with typed filters and stable pagination. Prefer "
            "search_memory / get_relevant_context for ordinary agent reads.",
            lambda session, payload: RetrievalMCPTools(session).search_statements(payload),
            request_model=SearchStatementsRequest,
            surface=McpToolSurface.ADVANCED,
        ),
        ToolSpec(
            name="explain_statement",
            description="Explain a statement with evidence.",
            handler=lambda statement_id: _call(
                lambda s: StatementMCPTools(s).explain_statement(statement_id)
            ),
            input_schema={
                "type": "object",
                "properties": {"statement_id": {"type": "string"}},
                "required": ["statement_id"],
            },
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "ensure_source",
            "Ensure a reusable provenance source (create or reuse by identity). "
            "Optionally link source.entity_id to an existing Document. Prefer this "
            "before ingest_source_content when you need a stable source_id first.",
            lambda session, payload: StatementMCPTools(session).ensure_source(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "ingest_source_content",
            "Attach text document content to a provenance source (and optionally an "
            "existing Document via document_entity_id). Prefer content + "
            "content_format in {html, markdown, text}. Preserves the exact original "
            "and canonicalizes (HTML→Markdown v1). Use for OCR/transcription or "
            "article bodies — not PDF/binary blobs (unsupported). Does not create "
            "domain Statements; avoids duplicating already-asserted facts.",
            lambda session, payload: StatementMCPTools(session).ingest_source_content(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_source_content",
            "Fetch latest or specific source content revision by source_id, "
            "document_entity_id, or revision_id (include_original to read preserved "
            "original text, e.g. German OCR).",
            lambda session, payload: StatementMCPTools(session).get_source_content(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "search_source_content",
            "Lexical search over canonical source content; returns passages with "
            "revision-qualified locators. Filter by source_id or document_entity_id.",
            lambda session, payload: StatementMCPTools(session).search_source_content(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "add_evidence",
            "Attach evidence to a statement (link statement → source/excerpt). "
            "Not required to store document body text — use ingest_source_content "
            "for that.",
            lambda session, payload: StatementMCPTools(session).add_evidence(payload),
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "supersede_statement",
            "Low-level supersession by previous_statement_id. Prefer correct_statement "
            "for ordinary corrections (user intent, not storage semantics).",
            lambda session, payload: StatementMCPTools(session).supersede_statement(payload),
            request_model=SupersedeStatementRequest,
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "correct_statement",
            "Correct temporal validity or object of a fact (immutable history via "
            "supersession). Prefer this over assert+manual cleanup or supersede_statement.",
            lambda session, payload: StatementMCPTools(session).correct_statement(payload),
            request_model=CorrectStatementRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "retract_statement",
            "Retract a fact (soft; does not delete). Idempotent. Optional reason stored "
            "in statement metadata.",
            lambda session, payload: StatementMCPTools(session).retract_statement(payload),
            request_model=RetractStatementRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "repair_supersession_integrity",
            "Repair a corrupted supersession edge for an open memory-quality issue. "
            "Pass issue_id from quality_warnings and an explicit successor_statement_id. "
            "Server revalidates; does not guess successors.",
            lambda session, payload: StatementMCPTools(session).repair_supersession_integrity(
                payload
            ),
            request_model=RepairSupersessionIntegrityRequest,
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="get_timeline",
            description="Get an entity's statement timeline ordered by time.",
            handler=lambda entity_id: _call(lambda s: StatementMCPTools(s).get_timeline(entity_id)),
            input_schema={
                "type": "object",
                "properties": {"entity_id": {"type": "string"}},
                "required": ["entity_id"],
            },
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="find_conflicts",
            description="Find conflicts for an entity or statement.",
            handler=lambda entity_id=None, statement_id=None, status="open": _call(
                lambda s: StatementMCPTools(s).find_conflicts(
                    entity_id=entity_id,
                    statement_id=statement_id,
                    status=status,
                )
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "entity_id": {"type": "string"},
                    "statement_id": {"type": "string"},
                    "status": {"type": "string", "default": "open"},
                },
            },
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "assert_batch",
            "Atomically create entities and statements in one transaction (e.g. an "
            "Observation plus observationOf/observationType/numericValue/unit). "
            "Rolls back entirely on ambiguity/rejection. Default response_mode="
            "compact (summary + client_item_id→id maps + full failure details); "
            "use response_mode=full only for small batches/debugging. Dry-run ids "
            "are provisional — commit with the original client_item_id payload. "
            "Prefer assert_statement for ordinary single-fact writes. "
            "Constructable batches use prepare/commit internally.",
            lambda session, payload: StatementMCPTools(session).assert_batch(payload),
            request_model=AssertBatchRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "stage_changes",
            "Prepare a durable execution plan (universal mutation engine). "
            "Returns READY/BLOCKED/ACCEPTED. Use commit_changes for explicit commit, "
            "or commit_policy=auto. dry_run=true stages a READY preview plan without "
            "persisting knowledge; that preview is not authorization to commit. "
            "dry_run=true with commit_policy=auto is rejected. Prefer async for large imports.",
            lambda session, payload: OperationsMCPTools(session).stage_changes(payload),
            request_model=PrepareConstructedRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "commit_changes",
            "Commit a READY execution plan by plan_id (decision-free applicator). "
            "dry_run is not supported; commit is the persist action. "
            "Plans staged with dry_run=true are previews and cannot be committed.",
            lambda session, payload: OperationsMCPTools(session).commit_changes(payload),
            request_model=CommitPlanRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "discard_changes",
            "Discard an uncommitted execution plan by plan_id. Preserves the plan "
            "row and audit history. Discarded plans cannot be committed. "
            "dry_run is not supported.",
            lambda session, payload: OperationsMCPTools(session).discard_changes(payload),
            request_model=DiscardPlanRequest,
        ),
        _payload_tool(
            "get_changeset",
            "Get execution plan / changeset status by plan_id.",
            lambda session, payload: OperationsMCPTools(session).get_changeset(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_notifications",
            "List notification inbox items. Use recipient_actor_key when a delegated "
            "assistant (e.g. Trim) reads the owner inbox; requires configured delegates.",
            lambda session, payload: OperationsMCPTools(session).get_notifications(payload),
            request_model=ListNotificationsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "acknowledge_notifications",
            "Acknowledge notification inbox items.",
            lambda session, payload: OperationsMCPTools(session).acknowledge_notifications(
                payload
            ),
            request_model=AcknowledgeNotificationsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_time_events",
            "List TimeEvents by temporal window and/or concerned entity_id "
            "(functional domain; not ULKM Event statements). Order is start_at ASC, "
            "id ASC. offset is deterministic on an unchanged dataset; use "
            "after_start_at + after_id when concurrent inserts or deletes are possible.",
            lambda session, payload: TimeEventsMCPTools(session).get_time_events(payload),
            request_model=ListTimeEventsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_time_event_context",
            "Get one TimeEvent with its concerned entity_ids.",
            lambda session, payload: TimeEventsMCPTools(session).get_time_event_context(payload),
            request_model=GetTimeEventRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "upsert_time_event",
            "Create or update a TimeEvent and replace its entity association set "
            "(≥1 entity required). Atomic via prepare/commit.",
            lambda session, payload: TimeEventsMCPTools(session).upsert_time_event(payload),
            request_model=UpsertTimeEventRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "delete_time_event",
            "Hard-delete a TimeEvent (cascades association rows only).",
            lambda session, payload: TimeEventsMCPTools(session).delete_time_event(payload),
            request_model=DeleteTimeEventRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "create_learning_scope",
            "Create a draft Learning curriculum scope version.",
            lambda session, payload: LearningMCPTools(session).create_learning_scope(payload),
            request_model=UpsertLearningScopeRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "upsert_learning_scope_node",
            "Upsert a draft Learning scope tree node (serialized per scope).",
            lambda session, payload: LearningMCPTools(session).upsert_learning_scope_node(
                payload
            ),
            request_model=UpsertLearningScopeNodeRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "publish_learning_scope",
            "Validate and publish a Learning scope (immutable thereafter).",
            lambda session, payload: LearningMCPTools(session).publish_learning_scope(payload),
            request_model=PublishLearningScopeRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "clone_learning_scope_version",
            "Clone a Learning scope into a new draft version.",
            lambda session, payload: LearningMCPTools(session).clone_learning_scope_version(
                payload
            ),
            request_model=CloneLearningScopeRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "list_learning_scopes",
            "List Learning scopes, optionally filtered by curriculum entity.",
            lambda session, payload: LearningMCPTools(session).list_learning_scopes(payload),
            request_model=ListLearningScopesRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_learning_scope_tree",
            "Get a Learning scope and its tree nodes.",
            lambda session, payload: LearningMCPTools(session).get_learning_scope_tree(payload),
            request_model=GetLearningScopeTreeRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "enroll_learning_scope",
            "Enroll a learner in a published Learning scope version.",
            lambda session, payload: LearningMCPTools(session).enroll_learning_scope(payload),
            request_model=EnrollLearningScopeRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "migrate_learning_enrollment",
            "Close prior enrollment and create a new one for a newer scope version.",
            lambda session, payload: LearningMCPTools(session).migrate_learning_enrollment(
                payload
            ),
            request_model=MigrateLearningEnrollmentRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "list_learning_enrollments",
            "List Learning enrollments for a learner (learner-scoped authz).",
            lambda session, payload: LearningMCPTools(session).list_learning_enrollments(
                payload
            ),
            request_model=ListLearningEnrollmentsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "upsert_learning_item",
            "Upsert a personal LearningItem (mastery state) for a learner/target.",
            lambda session, payload: LearningMCPTools(session).upsert_learning_item(payload),
            request_model=UpsertLearningItemRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "list_learning_items",
            "List LearningItems for a learner (learner-scoped authz).",
            lambda session, payload: LearningMCPTools(session).list_learning_items(payload),
            request_model=ListLearningItemsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "record_learning_assessment",
            "Record an assessment session with results; mastery via full-history replay.",
            lambda session, payload: LearningMCPTools(session).record_learning_assessment(
                payload
            ),
            request_model=RecordLearningAssessmentRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "correct_learning_assessment_result",
            "Append a superseding correction; replays mastery retrospectively.",
            lambda session, payload: LearningMCPTools(
                session
            ).correct_learning_assessment_result(payload),
            request_model=CorrectLearningAssessmentResultRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "list_learning_assessments",
            "List assessment history for a learner (learner-scoped authz). "
            "Lightweight: ids, actors, timestamps, and method only. Use "
            "get_learning_assessment for evidence and historical policy versions.",
            lambda session, payload: LearningMCPTools(session).list_learning_assessments(
                payload
            ),
            request_model=ListLearningAssessmentsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_learning_assessment",
            "Get one assessment with complete evidence, results, and the evaluation "
            "and mastery policy versions as applied. Learner-scoped authz.",
            lambda session, payload: LearningMCPTools(session).get_learning_assessment(
                payload
            ),
            request_model=GetLearningAssessmentRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_curriculum_progress",
            "Split Learning metrics for an enrollment: coverage, assessed mastery, "
            "demonstrated mastery, scope readiness, and curriculum readiness. "
            "ready remains a compatibility alias of scope_ready; completion_ratio "
            "keeps legacy threshold-aware semantics.",
            lambda session, payload: LearningMCPTools(session).get_curriculum_progress(payload),
            request_model=GetCurriculumProgressRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_learning_mastery_as_of",
            "Query mastery as-known-at (recorded) or retrospective (assessed) time. "
            "Optional estimation_policy_version or compare_shadow adds a read-only "
            "experimental comparison. Shadow results are not authoritative.",
            lambda session, payload: LearningMCPTools(session).get_learning_mastery_as_of(
                payload
            ),
            request_model=GetLearningMasteryAsOfRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_statistics",
            "Return current AtlasSynapse statistics from the published metric catalogue. "
            "Deterministic aggregates; not LLM-generated. Read-only.",
            lambda session, payload: StatisticsMCPTools(session).get_statistics(payload),
            request_model=GetStatisticsRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_statistics_breakdown",
            "Break down one catalogue metric by a documented grouping dimension.",
            lambda session, payload: StatisticsMCPTools(session).get_statistics_breakdown(
                payload
            ),
            request_model=GetStatisticsBreakdownRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "get_statistics_timeseries",
            "Return a UTC daily event series for a documented historical-event metric. "
            "Creation timestamps are events, not reconstructed historical state.",
            lambda session, payload: StatisticsMCPTools(session).get_statistics_timeseries(
                payload
            ),
            request_model=GetStatisticsTimeseriesRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "search_memory",
            "Search memory (entities + statements). Prefer this for ordinary agent lookup. "
            "Claims and Claim-binding statements are excluded unless include_claims=true.",
            lambda session, payload: RetrievalMCPTools(session).search_semantic_memory(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "search_semantic_memory",
            "Search semantic memory (advanced alias of search_memory). "
            "Claims excluded unless include_claims=true.",
            lambda session, payload: RetrievalMCPTools(session).search_semantic_memory(payload),
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "get_relevant_context",
            "Compose the relevant memory context for an entity (preferred agent read). "
            "Claims excluded for ordinary entities unless include_claims=true; "
            "direct Claim entity_id lookup returns Claim structure.",
            lambda session, payload: RetrievalMCPTools(session).get_relevant_context(payload),
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "query_observations",
            "Retrieve a paginated typed Observation series for an entity "
            "(observationOf + observationType + numericValue + unit) in one call. "
            "Supports type/date filters and chronological sort. Prefer this over "
            "N+1 get_timeline/search_statements for measurement trajectories. "
            "Incomplete/ambiguous observations are reported in skipped/ambiguous.",
            lambda session, payload: RetrievalMCPTools(session).query_observations(payload),
            request_model=QueryObservationsRequest,
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="get_class",
            description="Look up an ontology class.",
            handler=_get_class,
            input_schema={
                "type": "object",
                "properties": {
                    "class_key": {"type": "string"},
                    "class_id": {"type": "string"},
                    "alias": {"type": "string"},
                    "namespace_key": {"type": "string", "default": "core"},
                },
            },
            surface=McpToolSurface.ADVANCED,
        ),
        ToolSpec(
            name="get_predicate",
            description="Look up an ontology predicate.",
            handler=_get_predicate,
            input_schema={
                "type": "object",
                "properties": {
                    "predicate_key": {"type": "string"},
                    "predicate_id": {"type": "string"},
                    "alias": {"type": "string"},
                    "namespace_key": {"type": "string", "default": "core"},
                },
            },
            surface=McpToolSurface.ADVANCED,
        ),
        ToolSpec(
            name="search_ontology",
            description=(
                "Discover ontology classes, predicates, and aliases by meaning "
                "(namespace default core). Use when the right class/predicate is "
                "uncertain, before proposing a new concept, or after a schema/"
                "validation failure — not mechanically before every assertion when "
                "the workflow already has verified semantic context."
            ),
            handler=lambda query, namespace_key="core", limit=25: _call(
                lambda s: OntologyMCPTools(s).search_ontology(
                    query=query,
                    namespace_key=namespace_key,
                    limit=limit,
                )
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "namespace_key": {"type": "string"},
                    "limit": {"type": "integer", "default": 25},
                },
                "required": ["query"],
            },
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="get_ontology_context",
            description=(
                "Inspect a class and its applicable predicates/constraints. "
                "Use after search_ontology (or when a class_key is already known) "
                "to choose how to model a fact before assert_statement / "
                "assert_batch / propose_*. Prefer reuse over proposing duplicates."
            ),
            handler=_get_ontology_context,
            input_schema={
                "type": "object",
                "properties": {
                    "class_key": {"type": "string"},
                    "class_id": {"type": "string"},
                    "alias": {"type": "string"},
                    "namespace_key": {"type": "string", "default": "core"},
                },
            },
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="get_ontology_proposal",
            description="Fetch an ontology proposal by id.",
            handler=get_proposal_handler,
            input_schema=get_proposal_schema,
            surface=McpToolSurface.AGENT,
        ),
        ToolSpec(
            name="get_proposal",
            description=(
                "Fetch an ontology proposal by id (advanced alias of get_ontology_proposal)."
            ),
            handler=get_proposal_handler,
            input_schema=get_proposal_schema,
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "propose_class",
            "Propose a new ontology class. On ambiguous overlap, response includes "
            "open_clarification_request. Use namespace_key='smoke' for disposable tests.",
            lambda session, payload: OntologyMCPTools(session).propose_class(payload),
            request_model=ProposeClassRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "propose_predicate",
            "Propose a new ontology predicate. Write fields are domain_keys/range_keys. "
            "Use namespace_key='smoke' for disposable tests.",
            lambda session, payload: OntologyMCPTools(session).propose_predicate(payload),
            request_model=ProposePredicateRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "propose_constraint",
            "Propose an ontology constraint.",
            lambda session, payload: OntologyMCPTools(session).propose_constraint(payload),
            request_model=ProposeConstraintRequest,
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "propose_alias",
            "Propose an ontology alias.",
            lambda session, payload: OntologyMCPTools(session).propose_alias(payload),
            request_model=ProposeAliasRequest,
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "propose_class_parent",
            "Propose a class parent link.",
            lambda session, payload: OntologyMCPTools(session).propose_class_parent(payload),
            request_model=ProposeClassParentRequest,
            surface=McpToolSurface.ADVANCED,
        ),
        _payload_tool(
            "apply_ontology_proposal",
            "Commit an applyable ontology proposal into the live ontology. "
            "Server revalidates gates; not a force/override. Requires ontology.apply.",
            lambda session, payload: OntologyMCPTools(session).apply_ontology_proposal(payload),
            request_model=ApplyProposalRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "challenge_ontology_review",
            "Challenge a reject/reuse/manual_review decision, or retry after "
            "outcome_reason=review_failed, with new rationale/evidence. Prefer "
            "answer_semantic_clarification when an open clarification_request_id exists.",
            lambda session, payload: OntologyMCPTools(session).challenge_ontology_review(payload),
            request_model=ChallengeOntologyReviewRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "answer_semantic_clarification",
            "Answer an ontology semantic clarification_request_id. Required field is "
            "`response` (string). Include semantic distinction and examples.",
            lambda session, payload: OntologyMCPTools(session).answer_semantic_clarification(
                payload
            ),
            request_model=AnswerSemanticClarificationRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "answer_identity_clarification",
            "Answer a write/identity clarification with chosen_entity_id, create_new, "
            "or reject. AtlasSynapse resumes the frozen operation.",
            lambda session, payload: StatementMCPTools(session).answer_identity_clarification(
                payload
            ),
            request_model=AnswerIdentityClarificationRequest,
            surface=McpToolSurface.AGENT,
        ),
        _payload_tool(
            "report_feedback",
            "Report an agent feedback observation about system quality.",
            lambda session, payload: FeedbackMCPTools(session).report_feedback(payload),
            surface=McpToolSurface.ADVANCED,
        ),
    ]


def build_mcp_tools(settings: Settings | None = None) -> list[ToolSpec]:
    """Tools visible under the configured MCP_TOOL_SURFACE."""
    cfg = settings or get_settings()
    return [
        tool
        for tool in build_all_mcp_tools()
        if tool_visible(cfg.mcp_tool_surface, name=tool.name, tool_surface=tool.surface)
    ]


def _agent_instructions(cfg: Settings) -> str:
    if cfg.mcp_tool_surface == "option_b":
        return (
            "AtlasSynapse Option B memory tools (MCP_TOOL_SURFACE=option_b). "
            f"Actor '{cfg.mcp_actor_key}' is injected — do not supply actor_key. "
            "Reads: search_memory / get_relevant_context / get_timeline. "
            "Governed writes: stage_changes → get_changeset → commit_changes. "
            "Preview a READY plan with get_changeset (preview field). "
            "On BLOCKED ambiguity, inspect blockers and submit a new stage_changes "
            "with the chosen entity_id or force_create_subject/object. "
            "Corrections use supersedes; withdrawals use retracts. "
            "Provenance: sources / source_contents / evidence on stage_changes. "
            "Ontology: propose_class or propose_predicate, then stage_changes "
            "ontology_applies when READY_TO_APPLY. Mutations need request_id + "
            "idempotency_key. Legacy assert/correct/retract tools are not on this surface."
        )
    if cfg.mcp_tool_surface == "agent":
        return (
            "AtlasSynapse agent memory tools (MCP_TOOL_SURFACE=agent). "
            f"Actor '{cfg.mcp_actor_key}' is injected — do not supply actor_key. "
            "Prefer search_memory / get_relevant_context for reads. "
            "Compatibility catalog: legacy assert_statement / correct_statement / "
            "retract_statement remain available; prefer stage_changes → "
            "get_changeset → commit_changes for governed writes. "
            "Document bodies: ingest_source_content with content_format "
            "html|markdown|text (not PDF/binary); get_source_content / "
            "search_source_content to read/search; pass document_entity_id to "
            "attach to an existing Document without re-asserting facts. "
            "Use answer_identity_clarification when outcome=CLARIFY. "
            "Ontology: propose_class or propose_predicate, then apply_ontology_proposal "
            "when READY_TO_APPLY. Knowledge writes that support preview use stage_changes "
            "then commit_changes, or dry_run=true on tools that still advertise it. "
            "A dry_run preview plan cannot be committed; discard unused plans via HTTP. "
            "Learning mutations AUTO-commit immediately; they reject dry_run and unknown "
            "fields and do not stage. After recording, retrieve evidence with "
            "get_learning_assessment; list_learning_assessments is an index only. "
            "When recording a Learning assessment, capture learning-evidence-v1 metadata "
            "in result evidence when known: question_key, question_version, observation_kind, "
            "cluster_key, option_count or guess_probability, slip_probability, rubric counts "
            "and criteria, difficulty, and cognitive_level. Leave unknown fields absent; "
            "do not invent difficulty, guessing, slip, or correlation values. "
            "Historical evidence stays unchanged. Compare experimental mastery with "
            "get_learning_mastery_as_of using compare_shadow=true or a named shadow policy; "
            "EMA current_mastery remains authoritative. "
            "Interpret progress with assessment_coverage_ratio, average_assessed_mastery, "
            "demonstrated_mastery_ratio, and scope_ready. curriculum_ready is true only "
            "when the enrolled scope is marked complete. Overview counts use "
            "get_statistics / get_statistics_breakdown / get_statistics_timeseries. "
            "Mutations need request_id + "
            "idempotency_key."
        )
    return (
        "AtlasSynapse semantic memory tools. The MCP server injects actor_key "
        f"('{cfg.mcp_actor_key}'); clients must not guess it. Mutations still need "
        "request_id and idempotency_key. Prefer dry_run=true to preview writes. "
        "Ontology propose ≠ apply: after READY_TO_APPLY, call apply_ontology_proposal "
        "to commit (server revalidates; no force). Prefer correct_statement over "
        "supersede_statement for ordinary corrections. "
        f"mcp_tool_surface={cfg.mcp_tool_surface}."
    )


def build_mcp_server(settings: Settings | None = None) -> StdioMCPServer:
    """Construct the stdio MCP server with thin adapters over domain services."""
    cfg = settings or get_settings()
    cfg.validate_runtime_guards()
    configure_engine(cfg)
    return StdioMCPServer(
        name=cfg.app_name,
        instructions=_agent_instructions(cfg),
        tools=build_mcp_tools(settings=cfg),
        max_inflight=cfg.mcp_max_inflight,
    )


REGISTERED_TOOL_NAMES = tuple(tool.name for tool in build_all_mcp_tools())


def run_mcp_server(settings: Settings | None = None) -> None:
    """Run the configured MCP transport (stdio by default)."""
    cfg = settings or get_settings()
    if cfg.mcp_transport != "stdio":
        raise RuntimeError(
            f"MCP transport '{cfg.mcp_transport}' is not implemented; use MCP_TRANSPORT=stdio"
        )
    from semantic_memory.services.statistics.maintenance import start_usage_maintenance

    start_usage_maintenance(cfg)
    build_mcp_server(cfg).run()
