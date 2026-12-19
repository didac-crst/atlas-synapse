# Governance, provenance, recovery

## Capabilities and gates

Visibility ≠ authorization. Even listed tools may reject writes without the
right actor capabilities. Ontology apply revalidates at commit; there is no
force path.

Preview governed writes with `stage_changes` + `commit_policy=explicit`, then
`get_changeset` (`preview`). Commit only after the preview matches intent.
A READY plan is immutable.

## Provenance on the Option B surface

| Capability | Option B | Compatibility `agent` |
| --- | --- | --- |
| Assert / correct / retract facts | `stage_changes` | Also legacy tools |
| Ensure source / ingest body | `stage_changes` `sources` / `source_contents` | Also `ensure_source` / `ingest_source_content` |
| Read/search document bodies | `get_source_content` / `search_source_content` | Same |
| Statement↔source evidence | `stage_changes` `evidence` | `add_evidence` remains advanced |
| Optional `confidence` / `metadata` | Yes on plan statements | Yes |
| PDF / binary blob ingest | **No** | **No** |

**Honesty rule:** If only a fact was stored, say the **fact** was recorded —
do not claim a document body or evidence link was attached. If document text
was ingested, say the **text revision** was stored — do not claim a PDF binary
was stored. If no evidence op committed, do not claim statement-level evidence
rows.

Unknown source reliability stays null when provenance APIs are used — null is
not “perfect reliability”.

See also `documents.md`.

## Conflicts (related limit)

Open conflicts may be recorded server-side (`conflict_ids` on writes).
`find_conflicts` is advanced; resolve/dismiss are HTTP-only on the current
MCP registration. See `knowledge-evolution.md`. Do not invent a resolve.

## Quality / supersession repair

If responses surface memory-quality issues about supersession integrity, use
`stage_changes` `supersession_repairs` with the given `issue_id` and an explicit
`successor_statement_id`. Do not guess successors.

## Governance error recovery

1. Read stable `error_code` / outcome fields.
2. Fix inputs (unknown class → discover; ambiguity → clarify; open conflict →
   disclose coexistence / escalate — do not fake resolve).
3. Challenge ontology review only with new rationale/evidence via
   `challenge_ontology_review`.
4. Never invent “success” after a rejection.
