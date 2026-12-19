# Isolated MCP canary note

**Date:** 2026-12-18  
**Owner:** GO canary / NO-GO production MCP refresh ([2026-12-18c](milestone-m-owner-decisions-2026-12-18c.md))  
**M4:** NOT AUTHORIZED  

## What ran

| Check | Result |
| --- | --- |
| Image | `satellite-atlas-synapse:canary` from workspace (does not replace `:local` prod MCP) |
| DB | `atlas_synapse_m3_cutover_clone` only |
| Actor | `MCP_ACTOR_KEY=canary-assistant` |
| `tools/list` | **31** tools; includes `stage_changes`, `commit_changes`, and legacy asserts |
| MCP `stage_changes` | READY plan |
| MCP `commit_changes` | COMMITTED |
| Idempotent re-commit | COMMITTED (no new semantics) |
| Unknown plan_id | `VALIDATION_FAILED` structured error |
| Production API/MCP/tunnel | Unchanged |

## Commands

```bash
./scripts/m_mcp_canary_smoke.sh
```

Compose: `docker-compose.mcp-canary.yml` (profile `mcp-canary`).

## Phase 3 follow-up (2026-12-19)

See [milestone-m-phase3-report.md](milestone-m-phase3-report.md). Compatibility
and clean-break canaries ran on isolated clones. ChatGPT assistant-level
invocation is still outstanding. Production refresh remains unauthorized.
