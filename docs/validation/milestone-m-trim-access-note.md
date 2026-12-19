# Trim / consumer write-access verification

**Date:** 2026-12-18  
**Method:** Production DB read-only + running container env + tunnel config  
**Production mutations:** none  

## Verified production actors with `knowledge.write`

| Actor | Caps include write? | 90d write ops (sample) |
| --- | --- | --- |
| `chatgpt` | yes (+ ontology.apply) | Dominant writer: assert_statement 738, create_entity 133, assert_batch 101, propose_*, apply_proposal 31, … |
| `atlas-explorer-cleanup` | yes | create/assert/supersede/merge (cleanup) |
| `prod-smoke-reviewer` | yes | propose_class only (3) |
| `system` | admin | apply_proposal, propose_predicate, resolve_feedback, merge |
| `qo-deploy-denied` | **no** write | feedback.create only |

**No actor named `trim` exists** in production `actor` table.

## MCP / tunnel runtime

| Check | Result |
| --- | --- |
| Tunnel config | `/home/didac/.config/tunnel-client/atlas-synapse.yaml` → compose `mcp` profile |
| Running API/MCP env | `MCP_ACTOR_KEY=chatgpt` |
| `NOTIFICATION_INBOX_DELEGATE_KEYS` | **Unset** in running API and MCP containers |
| Default actor capabilities | includes `knowledge.write`, `ontology.apply` |

## Interpretation

1. **ChatGPT** (this connector) is a confirmed live writer of legacy MutationRunner tools.  
2. **Trim** has no distinct server-side actor. If Trim uses the same Secure MCP Tunnel / same `MCP_ACTOR_KEY=chatgpt`, its writes are **indistinguishable** from ChatGPT in `operation_log`.  
3. Absence of a Trim config file does **not** prove Trim cannot write; shared-actor tunnels collapse identity.  
4. Before removing legacy tools: migrate **all** traffic that appears under `chatgpt` (and `atlas-explorer-cleanup`) to `stage_changes` / `commit_changes`, and optionally give Trim a **dedicated actor key** if it must remain a separate assistant.

## Residual uncertainty

- OpenAI-side assistant/connector binding for “Trim” is not visible on this host.  
- Owner should confirm whether Trim uses the atlas-synapse tunnel or a different MCP endpoint.

## Required before legacy tool removal

- [ ] Owner confirms Trim’s connector (same tunnel vs other).  
- [ ] If shared: treat `chatgpt` audit volume as the consumer migration surface.  
- [ ] If separate: locate that endpoint and re-run this audit.  
- [ ] Prefer distinct `MCP_ACTOR_KEY` per assistant after cutover.
