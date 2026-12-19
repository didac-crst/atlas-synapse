"""MCP tool surface classification — visibility UX, not authorization."""

from __future__ import annotations

from enum import StrEnum


class McpToolSurface(StrEnum):
    """Which catalog a tool belongs to.

    Visibility is independent of capability checks: hiding a tool does not
    replace ontology.apply / knowledge.write / audit gates.
    """

    AGENT = "agent"
    ADVANCED = "advanced"
    ADMIN = "admin"


class McpToolSurfaceMode(StrEnum):
    """What the server advertises via tools/list (and will dispatch)."""

    AGENT = "agent"
    ADVANCED = "advanced"
    ADMIN = "admin"
    ALL = "all"
    OPTION_B = "option_b"


_SURFACE_RANK: dict[McpToolSurface, int] = {
    McpToolSurface.AGENT: 0,
    McpToolSurface.ADVANCED: 1,
    McpToolSurface.ADMIN: 2,
}


def surface_visible(mode: McpToolSurfaceMode | str, tool_surface: McpToolSurface | str) -> bool:
    """Return True if a tool on ``tool_surface`` is advertised under ``mode``.

    ``option_b`` is a named catalog, not a rank: callers that only know the
    tool's AGENT/ADVANCED/ADMIN tag cannot decide visibility. Use
    ``tool_visible`` when the tool name is available.
    """
    mode_value = McpToolSurfaceMode(mode)
    tool = McpToolSurface(tool_surface)
    if mode_value == McpToolSurfaceMode.ALL:
        return True
    if mode_value == McpToolSurfaceMode.OPTION_B:
        return False
    mode_as_surface = McpToolSurface(mode_value.value)
    return _SURFACE_RANK[tool] <= _SURFACE_RANK[mode_as_surface]


def tool_visible(
    mode: McpToolSurfaceMode | str,
    *,
    name: str,
    tool_surface: McpToolSurface | str,
) -> bool:
    """Return True if ``name`` is advertised and dispatchable under ``mode``."""
    mode_value = McpToolSurfaceMode(mode)
    if mode_value == McpToolSurfaceMode.OPTION_B:
        return name in OPTION_B_TOOL_NAMES
    return surface_visible(mode_value, tool_surface)


# Default agent catalog (names after aliases). Used for docs/tests.
AGENT_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "search_memory",
        "get_relevant_context",
        "get_timeline",
        "query_observations",
        "search_ontology",
        "get_ontology_context",
        "assert_statement",
        "assert_batch",
        "stage_changes",
        "commit_changes",
        "get_changeset",
        "get_notifications",
        "acknowledge_notifications",
        "get_time_events",
        "get_time_event_context",
        "upsert_time_event",
        "delete_time_event",
        "correct_statement",
        "retract_statement",
        "repair_supersession_integrity",
        "ensure_source",
        "ingest_source_content",
        "get_source_content",
        "search_source_content",
        "answer_identity_clarification",
        "propose_class",
        "propose_predicate",
        "get_ontology_proposal",
        "apply_ontology_proposal",
        "answer_semantic_clarification",
        "challenge_ontology_review",
    }
)


# Clean-break Option B catalog. Legacy governed write tools are absent;
# replacements go through stage_changes / get_changeset / commit_changes.
# TimeEvent writes and ontology draft-review stay because they are already
# plan-governed or operational draft workflows.
OPTION_B_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "search_memory",
        "get_relevant_context",
        "get_timeline",
        "query_observations",
        "search_ontology",
        "get_ontology_context",
        "stage_changes",
        "commit_changes",
        "get_changeset",
        "get_notifications",
        "acknowledge_notifications",
        "get_time_events",
        "get_time_event_context",
        "upsert_time_event",
        "delete_time_event",
        "get_source_content",
        "search_source_content",
        "propose_class",
        "propose_predicate",
        "get_ontology_proposal",
        "answer_semantic_clarification",
        "challenge_ontology_review",
    }
)


# Governed MCP writes that Option B removes. Compatibility `agent` still
# advertises them. Dispatch on option_b must treat these as unknown tools.
LEGACY_GOVERNED_MCP_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "create_entity",
        "assert_statement",
        "assert_batch",
        "supersede_statement",
        "correct_statement",
        "retract_statement",
        "repair_supersession_integrity",
        "ensure_source",
        "ingest_source_content",
        "add_evidence",
        "merge_entity",
        "add_entity_alias",
        "answer_identity_clarification",
        "apply_ontology_proposal",
        "apply_proposal",
    }
)
