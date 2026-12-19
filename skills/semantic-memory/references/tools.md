# Tools, versions, and missing-capability behavior

## Skill ↔ runtime relationship

| Field | Meaning |
| --- | --- |
| `metadata.atlas_synapse.skill_version` | This skill document revision |
| `requires_package_version_min` | Minimum AtlasSynapse package the workflows assume |
| `expected_tool_surface` | Prefer `option_b` (clean-break). Live ChatGPT may still advertise a stale catalog. |
| `expected_tools` | Declarative list of tools the Option B workflows teach |

`expected_tools` is **compatibility metadata** for documentation and CI. It is
**not** an automatic runtime check inside ChatGPT. In a live session, compare
needed tools to the exposed `tools/list`.

Do **not** treat a matching server-side `tools/list` as proof that ChatGPT has
migrated. Assistant-level discovery and invocation are required.

Package version may appear in server instructions / deploy notes. Advanced
diagnostics (`get_runtime_config`) are **not** on the Option B surface.

## Arg shapes

| Pattern | Tools | Notes |
| --- | --- | --- |
| Flat args | `search_ontology`, `get_ontology_context`, `get_timeline`, `get_ontology_proposal` | Top-level properties (`query`, `class_key`, …) |
| `{ "payload": { … } }` | Most mutations and composite reads (`search_memory`, `stage_changes`, `commit_changes`, `query_observations`, …) | Do not invent `actor_key` |
| Plan id | `get_changeset`, `commit_changes` | `plan_id` from `stage_changes` |

## Governed write replacement

| Legacy tool (compatibility / stale catalogs) | Option B path |
| --- | --- |
| `assert_statement` / `assert_batch` | `stage_changes` `statements` / `entities` |
| `correct_statement` | `stage_changes` `supersedes` |
| `retract_statement` | `stage_changes` `retracts` |
| `ensure_source` / `ingest_source_content` | `stage_changes` `sources` / `source_contents` |
| `add_evidence` | `stage_changes` `evidence` |
| `apply_ontology_proposal` | `stage_changes` `ontology_applies` then `commit_changes` |
| `answer_identity_clarification` | New `stage_changes` with chosen id or force-create flags |
| `repair_supersession_integrity` | `stage_changes` `supersession_repairs` |

On the **clean-break** surface those legacy names are absent and must not be
retried. On a **compatibility** catalog they may still be listed; prefer the
plan path.

## If a documented tool is missing

| Missing tool | Allowed behavior |
| --- | --- |
| `query_observations` | Disclose limitation. Do **not** reconstruct series by scraping `description` text. Offer `get_relevant_context` / `get_timeline` only as a weaker, explicitly labeled substitute. |
| `search_ontology` / `get_ontology_context` | Do not invent class/predicate keys. Ask the user for keys they already know, or stop before proposing. |
| `stage_changes` | The connector has not been refreshed to prepare/commit. Disclose that governed Option B writes are unavailable. If legacy write tools are present, use them only as the live catalog allows and say so. |
| `get_source_content` / `search_source_content` | Disclose; do not dump OCR into `description` or invent a parallel store. Do not claim PDF binary ingest. |
| `find_conflicts` / resolve tools | Expected absent on agent/Option B surfaces. Disclose open `conflict_ids`; do not invent resolve. |
| Any write tool | Prefer read-only help; never invent success. |

When several expected tools are absent, treat the connector as a **partial
surface** and state which workflows are unavailable.
