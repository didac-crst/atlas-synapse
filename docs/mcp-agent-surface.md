# MCP tool surfaces

## Principle

**Expose tools by agent intent, not by internal service capability.**

Tool visibility is **UX / context optimization**, not security. Capability checks,
review gates, idempotency, and audit still apply to every mutation.

## Surfaces

| Surface | Purpose | ChatGPT default |
| --- | --- | --- |
| `agent` | Compatibility catalog: reads + legacy writes + stage/commit | **Yes** (`MCP_TOOL_SURFACE=agent`) until authorized cutover |
| `option_b` | Clean-break catalog: reads + `stage_changes` / `get_changeset` / `commit_changes` | Isolated canary / proposed RC |
| `advanced` | Investigation / low-level | Usually no |
| `admin` | Ops / governance extras | No |
| `all` | Full registry | Dev / Cursor |

Configured via `MCP_TOOL_SURFACE`. One MCP server; `tools/list` and dispatch are
filtered. Production default remains **`agent`**. Isolated Phase 3 clean-break
uses **`option_b`**. HTTP governed writes are gated separately by
`HTTP_WRITE_SURFACE=legacy|option_b` (production default `legacy`).

## Counts (workspace)

| Catalog | Tool count |
| --- | ---: |
| Compatibility `agent` | **51** |
| Clean-break `option_b` | **25** in the Statistics workspace; production Option B remains unauthorized |

## Compatibility `agent` catalog

Includes supported reads, TimeEvents, ontology draft-review, notifications,
legacy governed writes (`assert_statement`, `assert_batch`, `correct_statement`,
`retract_statement`, `ensure_source`, `ingest_source_content`,
`answer_identity_clarification`, `apply_ontology_proposal`,
`repair_supersession_integrity`), plus `stage_changes`, `get_changeset`,
`commit_changes`, and the 17 Learning tools (curriculum authoring, enrollment,
assessments, evidence retrieval, mastery, and progress), plus `get_statistics`,
`get_statistics_breakdown`, and `get_statistics_timeseries`.
`get_learning_mastery_as_of` keeps the historical EMA response unless
`compare_shadow=true` or a named shadow policy is requested. Shadow results
are experimental and do not change `current_mastery` or readiness.
Learning mutations still
use the universal prepare/commit engine (`LEARNING_APPLY`, `CommitPolicy.AUTO`).
They AUTO-commit immediately, reject `dry_run` and unknown fields, and do not
stage. Knowledge writes that support preview still use `stage_changes` /
`commit_changes` or `dry_run=true` where that envelope is advertised.
A `dry_run=true` plan is a preview, not a staged commit authorization.
Discard remains off the 51-tool agent catalogue; operators use
`POST /v1/execution-plans/discard`.

## Clean-break `option_b` catalog

```text
search_memory
get_relevant_context
get_timeline
query_observations
search_ontology
get_ontology_context
get_statistics
get_statistics_breakdown
get_statistics_timeseries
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

Legacy governed writes are not advertised and are not dispatchable.
Replacements:

| Intent | Option B path |
| --- | --- |
| Store / batch / nested entities | `stage_changes` |
| Preview | `get_changeset` |
| Commit | `commit_changes` |
| Correct / retract | `supersedes` / `retracts` |
| Provenance | `sources` / `source_contents` / `evidence` |
| Ontology apply | `ontology_applies` |
| Identity clarification | new `stage_changes` after BLOCKED |
| MQ supersession repair | `supersession_repairs` |

Ontology **propose / challenge / semantic clarification** remain draft-review
workflows. TimeEvent writes stay because they already use prepare/commit.

## Production

Production remains on the compatibility `agent` catalog. Clean-break
`option_b` is not authorized. After the Learning catalog refresh, ChatGPT
must refresh the connector to discover the current agent catalog after each
approved deploy.
