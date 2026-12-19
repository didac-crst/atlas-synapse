#!/usr/bin/env python3
"""Phase 3 isolated MCP canary: compatibility then clean-break.

Never talks to production atlas_synapse or the ChatGPT tunnel.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from m_phase3_mcp_client import IsolatedMcpClient, McpCanaryError, envelope, parse_tool_result
from semantic_memory.mcp.surfaces import (
    AGENT_TOOL_NAMES,
    LEGACY_GOVERNED_MCP_WRITE_TOOLS,
    OPTION_B_TOOL_NAMES,
)
from semantic_memory.services.mutation_plan.source_authority import authority_metadata

REPORT: dict[str, Any] = {"compatibility": {}, "clean_break": {}, "http": {}, "failures": []}


def _ok(section: str, key: str, value: Any = True) -> None:
    REPORT.setdefault(section, {})[key] = value
    print(f"OK  {section}.{key}: {value}")


def _fail(section: str, key: str, detail: str) -> None:
    REPORT["failures"].append({"section": section, "check": key, "detail": detail})
    print(f"FAIL {section}.{key}: {detail}", file=sys.stderr)


def _stage_commit(client: IsolatedMcpClient, payload: dict[str, Any]) -> dict[str, Any]:
    staged = client.call("stage_changes", envelope(commit_policy="explicit", **payload))
    if staged.get("status") != "ready":
        raise McpCanaryError(f"expected READY, got {staged}")
    plan_id = staged["plan_id"]
    preview = client.call("get_changeset", {"plan_id": plan_id})
    if preview.get("status") != "ready":
        raise McpCanaryError(f"get_changeset not READY: {preview}")
    preview_body = preview.get("preview") or {}
    if not preview_body.get("initiating_actor_id") and not preview_body.get("actor_key"):
        raise McpCanaryError(f"preview missing actor identity: {preview_body}")
    committed = client.call("commit_changes", envelope(plan_id=plan_id))
    if committed.get("status") != "committed":
        raise McpCanaryError(f"expected COMMITTED, got {committed}")
    return committed


def _schema_has_stage_fields(tools: list[dict[str, Any]]) -> bool:
    by_name = {tool["name"]: tool for tool in tools}
    stage = by_name.get("stage_changes") or {}
    schema = stage.get("inputSchema") or stage.get("input_schema") or {}
    blob = json.dumps(schema)
    return "statements" in blob and "entities" in blob and "commit_policy" in blob


def run_compatibility() -> None:
    client = IsolatedMcpClient(profile="mcp-canary", service="mcp-canary")
    tools = client.tools_list()
    names = {tool["name"] for tool in tools}
    _ok("compatibility", "tool_count", len(names))
    missing = sorted(AGENT_TOOL_NAMES - names)
    extra_required = {"stage_changes", "commit_changes", "get_changeset", "assert_statement"}
    if missing or not extra_required <= names:
        _fail("compatibility", "tools_list", f"missing={missing} names={sorted(names)}")
        return
    _ok("compatibility", "legacy_and_new_advertised", True)
    _ok("compatibility", "schema_discovery", _schema_has_stage_fields(tools))

    # Comparative: legacy assert still works on compatibility surface.
    created = _stage_commit(
        client,
        {
            "entities": [
                {
                    "client_item_id": "doc",
                    "canonical_name": f"Compat Doc {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ]
        },
    )
    _ok("compatibility", "stage_get_commit", created["plan_id"])

    nested = _stage_commit(
        client,
        {
            "statements": [
                {
                    "client_item_id": "s1",
                    "predicate_key": "name",
                    "subject": {
                        "canonical_name": f"Compat Nested {uuid.uuid4().hex[:8]}",
                        "class_key": "Person",
                    },
                    "object_string": "nested-ok",
                }
            ]
        },
    )
    _ok("compatibility", "nested_entity_assert", nested["plan_id"])

    stmt_id = nested["result"]["created_statement_ids"][0]
    corrected = _stage_commit(
        client,
        {
            "supersedes": [
                {
                    "client_item_id": "c1",
                    "previous_statement_id": stmt_id,
                    "object_string": "nested-corrected",
                }
            ]
        },
    )
    _ok("compatibility", "correction_supersede", corrected["plan_id"])

    _run_shared_engine_scenarios(client, section="compatibility")
    _run_ontology_authz("compatibility", "mcp-canary", "mcp-canary")
    _run_async_worker(client, worker_service="worker-canary", profile="mcp-canary", section="compatibility")


def run_clean_break() -> None:
    client = IsolatedMcpClient(profile="mcp-cleanbreak", service="mcp-cleanbreak")
    tools = client.tools_list()
    names = {tool["name"] for tool in tools}
    _ok("clean_break", "tool_count", len(names))
    if names != set(OPTION_B_TOOL_NAMES):
        _fail(
            "clean_break",
            "tools_list",
            f"expected {sorted(OPTION_B_TOOL_NAMES)} got {sorted(names)}",
        )
        return
    leaked = sorted(names & LEGACY_GOVERNED_MCP_WRITE_TOOLS)
    if leaked:
        _fail("clean_break", "legacy_advertised", str(leaked))
        return
    _ok("clean_break", "legacy_writes_absent", True)
    _ok("clean_break", "schema_discovery", _schema_has_stage_fields(tools))

    for legacy in ("assert_statement", "correct_statement", "apply_ontology_proposal"):
        raw = client.call_raw(legacy, {})
        rejected = "error" in raw or (raw.get("result") or {}).get("isError")
        if not rejected:
            _fail("clean_break", f"dispatch_{legacy}", f"legacy tool executed: {raw}")
        else:
            _ok("clean_break", f"dispatch_{legacy}_rejected", True)

    created = _stage_commit(
        client,
        {
            "entities": [
                {
                    "client_item_id": "doc",
                    "canonical_name": f"Clean Doc {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ]
        },
    )
    _ok("clean_break", "stage_get_commit", created["plan_id"])
    nested = _stage_commit(
        client,
        {
            "statements": [
                {
                    "client_item_id": "s1",
                    "predicate_key": "name",
                    "subject": {
                        "canonical_name": f"Clean Nested {uuid.uuid4().hex[:8]}",
                        "class_key": "Person",
                    },
                    "object_string": "nested-ok",
                }
            ]
        },
    )
    _ok("clean_break", "nested_entity_assert", nested["plan_id"])
    stmt_id = nested["result"]["created_statement_ids"][0]
    corrected = _stage_commit(
        client,
        {
            "supersedes": [
                {
                    "client_item_id": "c1",
                    "previous_statement_id": stmt_id,
                    "object_string": "nested-corrected",
                }
            ]
        },
    )
    _ok("clean_break", "correction_supersede", corrected["plan_id"])
    _run_shared_engine_scenarios(client, section="clean_break")
    _run_ontology_authz("clean_break", "mcp-cleanbreak", "mcp-cleanbreak")
    _run_async_worker(
        client,
        worker_service="worker-cleanbreak",
        profile="mcp-cleanbreak",
        section="clean_break",
    )


def _run_shared_engine_scenarios(client: IsolatedMcpClient, *, section: str) -> None:
    suffix = uuid.uuid4().hex[:8]
    twin = f"Phase3 Twin {suffix}"
    left = _stage_commit(
        client,
        {
            "entities": [
                {
                    "client_item_id": "p1",
                    "canonical_name": twin,
                    "class_key": "Person",
                }
            ]
        },
    )
    # Second person with the same canonical name: force a distinct create via
    # a unique name then we rely on nested ambiguity using two existing twins.
    # CREATE of a duplicate name typically reuses or clarifies. Stage two unique
    # people, then add a shared alias is not on option_b. Use nested EntityInput
    # after committing two entities with identical names is hard if identity
    # reuses. Create unique names and then assert nested against a newly
    # duplicated Person by staging force_create.
    right_stage = client.call(
        "stage_changes",
        envelope(
            commit_policy="explicit",
            statements=[
                {
                    "client_item_id": "dup",
                    "predicate_key": "name",
                    "subject": {"canonical_name": twin, "class_key": "Person"},
                    "object_string": twin,
                    "force_create_subject": True,
                }
            ],
        ),
    )
    if right_stage.get("status") == "ready":
        client.call("commit_changes", envelope(plan_id=right_stage["plan_id"]))
        blocked = client.call(
            "stage_changes",
            envelope(
                commit_policy="explicit",
                statements=[
                    {
                        "client_item_id": "amb",
                        "predicate_key": "description",
                        "subject": {"canonical_name": twin, "class_key": "Person"},
                        "object_string": "needs-clarify",
                    }
                ],
            ),
        )
        if blocked.get("status") != "blocked":
            _fail(section, "ambiguity", f"expected BLOCKED, got {blocked}")
        else:
            _ok(section, "ambiguity_blocked", blocked["plan_id"])
            changeset = client.call("get_changeset", {"plan_id": blocked["plan_id"]})
            blockers = changeset.get("blockers") or []
            candidates = []
            for blocker in blockers:
                candidates.extend((blocker.get("details") or {}).get("candidates") or [])
            chosen = None
            if candidates:
                chosen = candidates[0]["id"]
            elif left.get("client_id_map", {}).get("p1"):
                chosen = left["client_id_map"]["p1"]
            if not chosen:
                _fail(section, "clarification_candidates", str(blockers))
            else:
                resumed = _stage_commit(
                    client,
                    {
                        "statements": [
                            {
                                "client_item_id": "amb2",
                                "predicate_key": "description",
                                "subject_entity_id": chosen,
                                "object_string": "clarified",
                            }
                        ]
                    },
                )
                _ok(section, "clarification_new_prepare", resumed["plan_id"])
    else:
        _fail(section, "force_create_duplicate", str(right_stage))

    stale_name = f"Stale Nested {uuid.uuid4().hex[:8]}"
    ready = client.call(
        "stage_changes",
        envelope(
            commit_policy="explicit",
            statements=[
                {
                    "client_item_id": "st",
                    "predicate_key": "name",
                    "subject": {"canonical_name": stale_name, "class_key": "Person"},
                    "object_string": stale_name,
                }
            ],
        ),
    )
    if ready.get("status") != "ready":
        _fail(section, "stale_prepare", str(ready))
    else:
        _stage_commit(
            client,
            {
                "entities": [
                    {
                        "client_item_id": "peer",
                        "canonical_name": stale_name,
                        "class_key": "Person",
                    }
                ]
            },
        )
        stale = client.call("commit_changes", envelope(plan_id=ready["plan_id"]))
        if stale.get("status") != "stale":
            _fail(section, "stale_commit", str(stale))
        else:
            _ok(section, "stale_response", stale.get("error_code") or "stale")

    source_ext = f"p3-{uuid.uuid4().hex[:8]}"
    sourced = _stage_commit(
        client,
        {
            "sources": [
                {
                    "client_item_id": "src",
                    "source_system": "phase3-canary",
                    "external_id": source_ext,
                    "title": f"Canary source {source_ext}",
                }
            ],
            "source_contents": [
                {
                    "client_item_id": "body",
                    "source_client_item_id": "src",
                    "content": f"Phase 3 canary document body {source_ext}",
                    "content_format": "text",
                }
            ],
        },
    )
    source_id = sourced["client_id_map"]["src"]
    content = client.call("get_source_content", {"source_id": source_id})
    if source_ext not in json.dumps(content):
        _fail(section, "source_content_read", str(content)[:500])
    else:
        _ok(section, "source_provenance", source_id)

    managed_name = f"Managed {uuid.uuid4().hex[:8]}"
    managed = _stage_commit(
        client,
        {
            "entities": [
                {
                    "client_item_id": "md",
                    "canonical_name": managed_name,
                    "class_key": "Document",
                }
            ],
            "statements": [
                {
                    "client_item_id": "ms",
                    "predicate_key": "description",
                    "subject_client_item_id": "md",
                    "object_string": "source-owned",
                    "metadata": authority_metadata(
                        managing_source_id=uuid.UUID(source_id)
                    ),
                }
            ],
        },
    )
    managed_stmt = managed["result"]["created_statement_ids"][0]
    denied = client.call(
        "stage_changes",
        envelope(
            commit_policy="explicit",
            supersedes=[
                {
                    "client_item_id": "bad",
                    "previous_statement_id": managed_stmt,
                    "object_string": "ordinary-overwrite",
                }
            ],
        ),
    )
    if denied.get("status") not in {"blocked", "failed"} and denied.get("error_code") not in {
        "SOURCE_AUTHORITY_REQUIRED",
        "SOURCE_AUTHORITY_DENIED",
    }:
        # stage_changes returns a plan view; BLOCKED is the expected deny.
        if denied.get("status") != "blocked":
            _fail(section, "source_authority_ordinary_supersede", str(denied)[:800])
        else:
            _ok(section, "source_authority_ordinary_supersede_blocked", True)
    else:
        _ok(section, "source_authority_ordinary_supersede_blocked", denied.get("status"))

    allowed = _stage_commit(
        client,
        {
            "supersedes": [
                {
                    "client_item_id": "good",
                    "previous_statement_id": managed_stmt,
                    "source_id": source_id,
                    "object_string": "source-updated",
                }
            ]
        },
    )
    _ok(section, "source_managed_supersede", allowed["plan_id"])

    proposed = client.call(
        "propose_class",
        envelope(
            key=f"P3{uuid.uuid4().hex[:8]}",
            label="Phase3 Canary Class",
            parent_keys=["Organization"],
            namespace_key="core",
        ),
    )
    proposal = proposed.get("proposal") or proposed
    proposal_id = proposal.get("id") or proposed.get("proposal_id")
    status = proposal.get("status") or proposed.get("status")
    if not proposal_id:
        _fail(section, "propose_class", str(proposed)[:800])
        return
    _ok(section, "ontology_draft", {"proposal_id": proposal_id, "status": status})
    applied = client.call(
        "stage_changes",
        envelope(
            commit_policy="explicit",
            ontology_applies=[{"client_item_id": "oa1", "proposal_id": proposal_id}],
        ),
    )
    if applied.get("status") == "ready":
        committed = client.call("commit_changes", envelope(plan_id=applied["plan_id"]))
        if committed.get("status") == "committed":
            _ok(section, "ontology_apply_via_plan", committed["plan_id"])
        else:
            _fail(section, "ontology_apply_via_plan", str(committed)[:800])
    else:
        _fail(
            section,
            "ontology_apply_via_plan",
            str({"status": applied.get("status"), "blockers": applied.get("blockers")}),
        )


def _run_async_worker(
    client: IsolatedMcpClient, *, worker_service: str, profile: str, section: str
) -> None:
    accepted = client.call(
        "stage_changes",
        envelope(
            commit_policy="auto",
            execution_mode="async",
            entities=[
                {
                    "client_item_id": "async1",
                    "canonical_name": f"Async {section} {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ],
        ),
    )
    if accepted.get("status") != "accepted":
        _fail(section, "async_accept", str(accepted))
        return
    plan_id = accepted["plan_id"]
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / "docker-compose.mcp-canary.yml"),
            "--profile",
            profile,
            "run",
            "--rm",
            "-T",
            worker_service,
        ],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        _fail(section, "worker_run", proc.stderr.decode()[-1000:])
        return
    deadline = time.time() + 20
    view: dict[str, Any] = {}
    while time.time() < deadline:
        view = client.call("get_changeset", {"plan_id": plan_id})
        if view.get("status") in {"committed", "failed", "blocked", "stale"}:
            break
        time.sleep(0.5)
    if view.get("status") != "committed":
        _fail(section, "async_worker_commit", str(view)[:800])
        return
    _ok(section, "async_worker_commit", plan_id)
    _run_worker_authz(client, worker_service=worker_service, profile=profile, section=section)


def _clone_url(section: str) -> str:
    db = (
        "atlas_synapse_p3_compat_clone"
        if section == "compatibility"
        else "atlas_synapse_p3_cleanbreak_clone"
    )
    return (
        "postgresql+psycopg://atlas_p3_canary:p3-canary-local-only@localhost:5432/" + db
    )


def _run_worker_authz(
    client: IsolatedMcpClient, *, worker_service: str, profile: str, section: str
) -> None:
    from sqlalchemy import create_engine, text

    actor_name = "canary-assistant" if section == "compatibility" else "canary-option-b"
    engine = create_engine(_clone_url(section), future=True)
    accepted = client.call(
        "stage_changes",
        envelope(
            commit_policy="auto",
            execution_mode="async",
            entities=[
                {
                    "client_item_id": "deny1",
                    "canonical_name": f"Denied {section} {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ],
        ),
    )
    if accepted.get("status") != "accepted":
        _fail(section, "worker_authz_accept", str(accepted))
        return
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE actor SET capabilities = '[\"knowledge.read\"]'::jsonb WHERE name = :name"),
            {"name": actor_name},
        )
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / "docker-compose.mcp-canary.yml"),
            "--profile",
            profile,
            "run",
            "--rm",
            "-T",
            worker_service,
        ],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    view = client.call("get_changeset", {"plan_id": accepted["plan_id"]})
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                UPDATE actor
                   SET capabilities = '["knowledge.read","knowledge.write","ontology.read","ontology.propose","ontology.apply","feedback.create"]'::jsonb
                 WHERE name = :name
                """
            ),
            {"name": actor_name},
        )
    if view.get("status") == "committed":
        _fail(section, "worker_retained_actor_authz", f"worker committed after revoke: {view}")
        return
    if proc.returncode not in {0, 1}:
        _fail(section, "worker_authz_run", proc.stderr.decode()[-500:])
        return
    _ok(
        section,
        "worker_retained_actor_authz",
        {"status": view.get("status"), "error_code": view.get("error_code")},
    )


def _run_ontology_authz(section: str, profile: str, service: str) -> None:
    from sqlalchemy import create_engine, text

    actor_name = "canary-no-ontology"
    engine = create_engine(_clone_url(section), future=True)
    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM actor WHERE name = :name"), {"name": actor_name}
        ).first()
        if not exists:
            conn.execute(
                text(
                    """
                    INSERT INTO actor (id, name, actor_type, status, capabilities)
                    VALUES (
                      gen_random_uuid(),
                      :name,
                      'agent',
                      'active',
                      '["knowledge.read","knowledge.write","ontology.read","ontology.propose"]'::jsonb
                    )
                    """
                ),
                {"name": actor_name},
            )
    restricted = IsolatedMcpClient(
        profile=profile,
        service=service,
        extra_env={"MCP_ACTOR_KEY": actor_name},
    )
    proposed = restricted.call(
        "propose_class",
        envelope(
            key=f"P3Deny{uuid.uuid4().hex[:8]}",
            label="Phase3 Deny Class",
            parent_keys=["Organization"],
            namespace_key="core",
        ),
    )
    proposal = proposed.get("proposal") or proposed
    proposal_id = proposal.get("id")
    if not proposal_id:
        _fail(section, "ontology_authz_propose", str(proposed)[:500])
        return
    raw = restricted.call_raw(
        "stage_changes",
        envelope(
            commit_policy="explicit",
            ontology_applies=[{"client_item_id": "oa1", "proposal_id": proposal_id}],
        ),
    )
    try:
        body = parse_tool_result(raw)
    except McpCanaryError:
        body = raw
    denied = (
        body.get("error_code") == "UNAUTHORIZED_OPERATION"
        or body.get("status") in {"blocked", "failed"}
        or (raw.get("result") or {}).get("isError")
    )
    if not denied:
        _fail(section, "ontology_authz_denied", str(body)[:800])
        return
    _ok(section, "ontology_apply_denied_without_capability", body.get("error_code") or body.get("status"))


def run_http() -> None:
    import urllib.error
    import urllib.request

    def _req(url: str, token: str | None, data: dict[str, Any] | None = None) -> tuple[int, Any]:
        body = None if data is None else json.dumps(data).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, data=body, headers=headers, method="GET" if data is None else "POST")
        try:
            with urllib.request.urlopen(request, timeout=15) as resp:
                raw = resp.read().decode()
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode()
            try:
                parsed = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                parsed = {"raw": raw}
            return exc.code, parsed

    compat = "http://127.0.0.1:5061"
    clean = "http://127.0.0.1:5062"
    code, live = _req(f"{compat}/health/live", None)
    _ok("http", "compat_live", {"status": code, "body": live})
    code, live = _req(f"{clean}/health/live", None)
    _ok("http", "clean_live", {"status": code, "body": live})

    code, denied = _req(
        f"{clean}/v1/statements",
        "canary-cleanbreak-http-token",
        {
            "actor_key": "canary-option-b",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "predicate_key": "description",
            "object_string": "nope",
            "subject": {"canonical_name": "Nope", "class_key": "Document"},
        },
    )
    if code != 409 or denied.get("error_code") != "LEGACY_WRITE_DISABLED":
        _fail("http", "clean_legacy_write_gate", f"{code} {denied}")
    else:
        _ok("http", "clean_legacy_write_gate", True)

    code, prepared = _req(
        f"{clean}/v1/execution-plans/prepare",
        "canary-cleanbreak-http-token",
        {
            "actor_key": "canary-option-b",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            "commit_policy": "auto",
            "entities": [
                {
                    "client_item_id": "http1",
                    "canonical_name": f"HTTP Clean {uuid.uuid4().hex[:8]}",
                    "class_key": "Document",
                }
            ],
        },
    )
    if code != 200 or prepared.get("status") != "committed":
        _fail("http", "clean_prepare_commit", f"{code} {prepared}")
    else:
        _ok("http", "clean_prepare_commit", prepared.get("plan_id"))

    code, read = _req(
        f"{clean}/v1/ontology/classes?class_key=Person",
        "canary-cleanbreak-http-token",
    )
    if code != 200:
        _fail("http", "clean_read_preserved", f"{code} {read}")
    else:
        _ok("http", "clean_read_preserved", True)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    sections = []
    if mode in {"all", "compatibility"}:
        sections.append(("compatibility", run_compatibility))
    if mode in {"all", "clean_break"}:
        sections.append(("clean_break", run_clean_break))
    if mode in {"all", "http"}:
        sections.append(("http", run_http))
    for name, runner in sections:
        try:
            runner()
        except Exception as exc:  # noqa: BLE001
            _fail(name, "exception", str(exc))
    out = ROOT / "docs/validation/milestone-m-phase3-canary-raw.json"
    out.write_text(json.dumps(REPORT, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"failures": REPORT["failures"]}, indent=2))
    return 1 if REPORT["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
