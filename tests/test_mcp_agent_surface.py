"""MCP tool-surface filtering: agent catalog vs full registry."""

from __future__ import annotations

import io
import json

from semantic_memory.config import Settings
from semantic_memory.mcp.server import build_all_mcp_tools, build_mcp_tools
from semantic_memory.mcp.stdio import StdioMCPServer
from semantic_memory.mcp.surfaces import (
    AGENT_TOOL_NAMES,
    LEARNING_TOOL_NAMES,
    LEGACY_GOVERNED_MCP_WRITE_TOOLS,
    OPTION_B_TOOL_NAMES,
    McpToolSurface,
    surface_visible,
    tool_visible,
)


def _line(message: dict[str, object]) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"


def test_agent_surface_is_small_and_intent_shaped() -> None:
    tools = build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))
    names = {tool.name for tool in tools}
    assert names == set(AGENT_TOOL_NAMES)
    assert len(names) == 51
    assert LEARNING_TOOL_NAMES <= names
    assert len(LEARNING_TOOL_NAMES) == 17
    assert "search_memory" in names
    assert "get_ontology_proposal" in names
    assert "get_proposal" not in names  # advanced alias only — no agent duplicate
    assert "get_relevant_context" in names
    assert "query_observations" in names
    assert "search_ontology" in names
    assert "get_ontology_context" in names
    assert "assert_statement" in names
    assert "assert_batch" in names
    assert "stage_changes" in names
    assert "commit_changes" in names
    assert "get_changeset" in names
    assert "get_notifications" in names
    assert "acknowledge_notifications" in names
    assert "get_time_events" in names
    assert "get_time_event_context" in names
    assert "upsert_time_event" in names
    assert "delete_time_event" in names
    assert "challenge_ontology_review" in names
    assert "correct_statement" in names
    assert "retract_statement" in names
    assert "repair_supersession_integrity" in names
    assert "ensure_source" in names
    assert "ingest_source_content" in names
    assert "get_source_content" in names
    assert "search_source_content" in names
    assert "add_evidence" not in names
    assert "supersede_statement" not in names
    assert "get_entity_neighborhood" not in names
    assert "search_entities" not in names
    assert "create_entity" not in names
    assert "get_class" not in names
    assert "get_predicate" not in names
    assert "get_runtime_config" not in names
    assert "get_statistics" in names
    assert "get_statistics_breakdown" in names
    assert "get_statistics_timeseries" in names


def test_advanced_includes_agent_plus_investigation() -> None:
    agent = {t.name for t in build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))}
    advanced = {t.name for t in build_mcp_tools(settings=Settings(mcp_tool_surface="advanced"))}
    assert agent <= advanced
    assert "supersede_statement" in advanced
    assert "get_entity_neighborhood" in advanced
    assert "search_semantic_memory" in advanced
    assert "get_runtime_config" in advanced


def test_all_surface_equals_full_registry() -> None:
    all_names = {t.name for t in build_mcp_tools(settings=Settings(mcp_tool_surface="all"))}
    registry = {t.name for t in build_all_mcp_tools()}
    assert all_names == registry
    # Before aliases the catalog was ~40; full registry still large.
    assert len(registry) >= 40


def test_surface_visibility_is_not_authorization() -> None:
    """Hiding a tool does not imply it lacks capabilities — only catalog UX."""
    assert surface_visible("agent", McpToolSurface.AGENT)
    assert not surface_visible("agent", McpToolSurface.ADVANCED)
    assert surface_visible("advanced", McpToolSurface.AGENT)
    assert surface_visible("advanced", McpToolSurface.ADVANCED)
    assert not surface_visible("advanced", McpToolSurface.ADMIN)
    assert surface_visible("all", McpToolSurface.ADMIN)
    assert not surface_visible("option_b", McpToolSurface.AGENT)
    assert tool_visible("option_b", name="stage_changes", tool_surface=McpToolSurface.AGENT)
    assert not tool_visible(
        "option_b", name="assert_statement", tool_surface=McpToolSurface.AGENT
    )


def test_agent_tools_list_excludes_advanced_over_stdio() -> None:
    tools = build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))
    stdin = io.BytesIO(
        _line({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        + _line({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + _line(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "supersede_statement",
                    "arguments": {"payload": {}},
                },
            }
        )
    )
    stdout = io.BytesIO()
    StdioMCPServer(
        name="AtlasSynapseTest",
        instructions="test",
        tools=tools,
        stdin=stdin,
        stdout=stdout,
    ).run()
    lines = [json.loads(line) for line in stdout.getvalue().decode().splitlines() if line]
    listed = {tool["name"] for tool in lines[1]["result"]["tools"]}
    assert "search_memory" in listed
    assert "record_learning_assessment" in listed
    assert "supersede_statement" not in listed
    # Unknown to this surface → method/tool error path
    call = lines[2]
    assert call["id"] == 3
    assert "error" in call or call.get("result", {}).get("isError")


def test_agent_scenario_coverage_catalog() -> None:
    """Main ChatGPT scenarios must be expressible with agent tools only."""
    names = {t.name for t in build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))}
    scenarios = {
        "Who is Didac?": {"search_memory", "get_relevant_context"},
        "What about Airbus role?": {"search_memory", "get_relevant_context", "get_timeline"},
        "Correct start date": {"correct_statement"},
        "Store new fact": {"assert_statement"},
        "Batch Observations": {"assert_batch"},
        "Resolve ambiguous Didac": {"answer_identity_clarification", "assert_statement"},
        "Propose ontology concept": {
            "search_ontology",
            "get_ontology_context",
            "propose_class",
            "propose_predicate",
        },
        "Discover how to model a measurement": {"search_ontology", "get_ontology_context"},
        "Challenge or retry review": {"challenge_ontology_review"},
        "Apply approved proposal": {"get_ontology_proposal", "apply_ontology_proposal"},
        "Repair bad supersession edge": {"repair_supersession_integrity"},
        "Typed observation series": {"query_observations"},
        "Attach OCR text to existing Document": {
            "ingest_source_content",
            "get_source_content",
        },
        "Search inside a document body": {"search_source_content"},
        "Stage a governed write": {"stage_changes", "commit_changes", "get_changeset"},
        "Create a curriculum": {"create_learning_scope", "upsert_learning_scope_node"},
        "Record a learning assessment": {"record_learning_assessment"},
        "Identify knowledge gaps": {
            "get_curriculum_progress",
            "list_learning_items",
            "get_learning_mastery_as_of",
        },
    }
    for scenario, required_any in scenarios.items():
        assert names & required_any, f"{scenario} missing tools from {required_any}"


def test_option_b_surface_is_clean_break() -> None:
    tools = build_mcp_tools(settings=Settings(mcp_tool_surface="option_b"))
    names = {tool.name for tool in tools}
    assert names == set(OPTION_B_TOOL_NAMES)
    assert len(names) == 25
    assert names.isdisjoint(LEGACY_GOVERNED_MCP_WRITE_TOOLS)
    assert "stage_changes" in names
    assert "commit_changes" in names
    assert "get_changeset" in names
    assert "search_memory" in names
    assert "propose_class" in names
    assert "challenge_ontology_review" in names
    assert "upsert_time_event" in names
    assert "get_source_content" in names
    assert "assert_statement" not in names
    assert "apply_ontology_proposal" not in names
    assert "ingest_source_content" not in names
    assert names.isdisjoint(LEARNING_TOOL_NAMES)


def test_option_b_dispatch_rejects_legacy_governed_writes() -> None:
    tools = build_mcp_tools(settings=Settings(mcp_tool_surface="option_b"))
    stdin = io.BytesIO(
        _line({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        + _line({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        + _line(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "assert_statement",
                    "arguments": {"payload": {}},
                },
            }
        )
        + _line(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "apply_ontology_proposal",
                    "arguments": {"payload": {}},
                },
            }
        )
    )
    stdout = io.BytesIO()
    StdioMCPServer(
        name="AtlasSynapseTest",
        instructions="test",
        tools=tools,
        stdin=stdin,
        stdout=stdout,
    ).run()
    lines = [json.loads(line) for line in stdout.getvalue().decode().splitlines() if line]
    listed = {tool["name"] for tool in lines[1]["result"]["tools"]}
    assert listed == set(OPTION_B_TOOL_NAMES)
    for call in lines[2:]:
        assert "error" in call or call.get("result", {}).get("isError")
