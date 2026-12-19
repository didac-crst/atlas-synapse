# ChatGPT connector migration blocker

**Date:** 2026-12-18  
**M4:** NOT AUTHORIZED  
**Status:** Open — blocks declaring ChatGPT migration complete. Phase 3 isolated canaries passed; live connector unchanged.  

## Owner verification

This ChatGPT session’s AtlasSynapse connector currently exposes legacy write tools (`assert_statement`, `assert_batch`, `correct_statement`, `retract_statement`, ontology tools) but **does not** expose `stage_changes` or `commit_changes`.

## Root cause (host inspection)

| Source | `stage_changes` / `commit_changes` | Agent tool count |
| --- | --- | --- |
| Workspace code (`feature/learning`) | Present in `AGENT_TOOL_NAMES` | **31** |
| Running MCP container `atlas-synapse-mcp-run-*` image `satellite-atlas-synapse:local` created **2026-12-01** | **Absent** | **22** |

The tunnel (`~/.config/tunnel-client/atlas-synapse.yaml`) starts MCP via compose against that **stale local image**. Server-side tests on the working tree do not update ChatGPT’s advertised tool list.

## Required before removing legacy tools

1. Build and deploy an application image that includes prepare/commit MCP tools (workspace head), **while keeping legacy tools advertised**.  
2. Restart/reconnect the ChatGPT-facing MCP tunnel so `tools/list` includes `stage_changes` and `commit_changes`.  
3. Verify assistant discovery and successful invocation (not only pytest).  
4. Migrate ChatGPT workflows/skill to prefer prepare/commit.  
5. Only then, at authorized cutover, remove legacy write surfaces.

**Owner decision 2026-12-18c:** production-facing MCP image refresh is **NO-GO**. Early connector validation uses the **isolated MCP canary** (`docker-compose.mcp-canary.yml` + `scripts/m_mcp_canary_smoke.sh`) on a clone DB with distinct actor credentials. Keep the ChatGPT tunnel and production services unchanged until separate explicit authorization after parity validation.

## Trim

Unconfirmed connector identity remains as in [milestone-m-trim-access-note.md](milestone-m-trim-access-note.md). Distinct actor requires distinct authenticated credentials — not a client-supplied name under shared `MCP_ACTOR_KEY=chatgpt`.
