# Proposed release-candidate tool surface (Option B)

**Date:** 2026-12-19  
**Status:** Proposed for a future authorized RC. **Not deployed.**  
**Production MCP refresh / M4:** NOT AUTHORIZED  

This is the clean-break consumer surface validated on the isolated canary.
It is not the live ChatGPT catalog.

## MCP (`MCP_TOOL_SURFACE=option_b`) — 22 tools

```text
search_memory
get_relevant_context
get_timeline
query_observations
search_ontology
get_ontology_context
get_ontology_proposal
stage_changes
get_changeset
commit_changes
get_notifications
acknowledge_notifications
get_time_events
get_time_event_context
upsert_time_event
delete_time_event
get_source_content
search_source_content
propose_class
propose_predicate
answer_semantic_clarification
challenge_ontology_review
```

## HTTP (`HTTP_WRITE_SURFACE=option_b`)

Governed MutationRunner routes return `409 LEGACY_WRITE_DISABLED`:

- `POST /v1/entities`, `/merge`, `/aliases`
- `POST /v1/statements`, `/supersede`, `/correct`, `/retract`
- `POST /v1/statements/answer-identity-clarification`
- `POST /v1/memory-quality/repair-supersession`
- `POST /v1/batches/assert`
- `POST /v1/sources/ensure`, `/v1/sources/content`, `/v1/evidence`
- `POST /v1/proposals/apply`

Preserved:

- Reads (entities, statements, timeline, retrieval, ontology, source content)
- `POST /v1/execution-plans/prepare` and `/commit`
- Ontology draft-review (`propose_*`, challenge, semantic clarification)
- Operational conflict resolve/dismiss, feedback, notifications, actor ensure
- Learning and TimeEvent HTTP writes (already prepare/commit)

## Replacement map

| Removed governed tool | RC path |
| --- | --- |
| `assert_statement` / `assert_batch` / `create_entity` | `stage_changes` |
| `correct_statement` / `supersede_statement` | `stage_changes.supersedes` |
| `retract_statement` | `stage_changes.retracts` |
| `ensure_source` / `ingest_source_content` / `add_evidence` | `sources` / `source_contents` / `evidence` |
| `apply_ontology_proposal` | `ontology_applies` then `commit_changes` |
| `answer_identity_clarification` | BLOCKED → new `stage_changes` |
| `repair_supersession_integrity` | `supersession_repairs` |
| `merge_entity` / `add_entity_alias` | `merges` / `aliases` |

## Production default until authorized cutover

Keep `MCP_TOOL_SURFACE=agent` and `HTTP_WRITE_SURFACE=legacy`. Do not refresh
the ChatGPT tunnel from this proposal alone.
