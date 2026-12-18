# Knowledge Ingestion v1 — governed semantic compilation

Design contract for Milestone H (ingestion policy). Implementation on branch
`next` must align with the universal prepare/commit engine
([ADR-012](adr/ADR-012-universal-prepare-commit.md),
[next-architecture.md](next-architecture.md)).

This is **not** a bulk assert API. It is a semantic compilation pipeline that
decides **what becomes durable memory**. After Milestone I, ingestion is an
**intent producer**: extraction/resolution feed prepare; commit applies
immutable plans. It must not retain a competing mutation execution path.

```text
source
  → candidate semantic representation
  → identity / ontology / semantic resolution (dependency fixpoint)
  → prepare (universal engine) → READY changeset(s)
  → clarification where genuinely necessary
  → commit(plan_id) (Statement and/or Claim)
  → Memory Quality inspection
```

---

## Locked invariants

1. Ordinary positive facts use the existing `Statement` path.
2. Hypotheses, recommendations, questions (and unsafe assertions) become durable
   `Claim` entities — never bare domain triples pretending to be facts.
3. Claim interiors are **not** world beliefs (retrieval invariant).
4. `claimPredicateKey` is descriptive proposition structure only; it must never
   expand into an asserted domain triple. Claim promotion is out of V1.
5. Speech-act link is a single predicate: `Document --makesClaim--> Claim`, plus
   `epistemicKind`. No separate hypothesizes/recommends/posesQuestion predicates.
6. Claim identity is **source-scoped** (occurrence), never globally merged by
   proposition text/SPO.
7. Commits use the universal prepare/commit applicator (Milestone I), applying
   closed plans via low-level statement/entity/evidence writes — never
   `assert_batch` as the ingestion commit path, and never a second ad-hoc
   executor. New durable ingestion **working-state** tables remain; do not
   overload `ingestion_batch`. Independently READY components → separate
   atomic changesets.
8. Budgets are operational guardrails, not semantic correctness. Exhaustion →
   resumable `paused`, not failure.
9. Ontology evolution only on representational necessity; reuse propose ≠ apply.
   No auto-apply from ingestion.

---

## Ontology bootstrap (minimal)

| Kind | Key | Notes |
| --- | --- | --- |
| Class | `Claim` | `Claim ⊑ Thing` |
| Predicate | `makesClaim` | **domain: Document**, range: Claim, cardinality many |
| Predicate | `claimText` | Claim → string; **mandatory** on every Claim |
| Predicate | `claimSubject` | Claim → Thing; optional structured projection |
| Predicate | `claimPredicateKey` | Claim → string; optional; non-assertive |
| Predicate | `claimObject` | Claim → Thing; optional |
| Predicate | `claimObjectString` | Claim → string; optional literal object |
| Predicate | `epistemicKind` | Claim → string |
| Predicate | `claimPolarity` | Claim → string (`positive` \| `negative`) |
| Predicate | `claimStatus` | Claim → string (lifecycle) |
| Predicate | `claimDerivation` | Claim → string |
| Predicate | `aboutEntity` | Claim → Thing; optional denorm for “claims about X” |

### `makesClaim` semantics

```text
document --makesClaim--> claim
```

means: **this source artifact presents/records this claim** — not necessarily
that the document’s author personally endorses it.

Speaker attribution (`Claim --attributedTo--> Person`) is deferred.

### Every package has a Document

Every ingestion creates or reuses a durable `Source` + `SourceContentRevision`
and a corresponding **`Document` entity** that is the `makesClaim` subject, even
when the input was raw YAML, JSON, markdown, or a conversation export.

### `epistemicKind` values (V1)

```text
hypothesis
recommendation
question
assertion          # fallback only — see commit policy
```

Normal positive factual assertions do **not** become Claims.

---

## Claim identity (invariant)

```text
Claim identity =
  source_content_revision_id
  + candidate_key
```

(or an equivalent deterministic key derived from those).

Two documents stating the same proposition → **two Claim occurrences**.

Document A rejecting a recommendation must not flip Document B’s Claim to
`rejected`.

Proposition-level clustering (`semanticallyEquivalentProposition`) is **out of
V1**.

Claims must **not** use Person/Organization-style global identity merge.

---

## Polarity vs lifecycle vs candidate epistemic status

Keep dimensions separate:

| Field | Where | Values |
| --- | --- | --- |
| `polarity` | candidate + Claim | `positive` \| `negative` |
| `claimStatus` / lifecycle | Claim (and mirrored on candidate at extract) | `active` \| `rejected` \| `superseded` \| `open` \| `answered` |
| `epistemic_status` | **candidate** (extraction output) | same lifecycle set; commit copies to `claimStatus` |

`rejected` is **not** a polarity value.

Examples:

```text
“Maybe AtlasSynapse should use AGPL.”
  kind=recommendation|hypothesis, polarity=positive, epistemic_status=active

Later rejected:
  claimStatus=rejected  (polarity stays positive)

“AtlasSynapse should not replace CRM.”
  kind=recommendation, polarity=negative, epistemic_status=active
```

`source_context_path` is **evidence explaining extraction** (e.g. under
`rejected_or_weakened_hypotheses`). Commit must **not** parse path strings
(`if "rejected" in path`). Extraction sets `epistemic_status` explicitly.

---

## Commit policy

| Candidate | Live representation |
| --- | --- |
| `kind=assertion`, `polarity=positive`, safely representable as domain fact | Ordinary `Statement` |
| `kind=assertion` that cannot safely become a domain Statement (e.g. generic negation) | `Claim` with `epistemicKind=assertion` |
| `hypothesis` / `recommendation` / `question` | `Claim` with matching `epistemicKind` |
| Inner proposition of any Claim | Never auto-asserted as a domain triple |

Strict rule:

> A hypothesis/recommendation/question (and fallback assertion Claim) must never
> be committed as though its inner proposition were an ordinary world fact.

---

## Schema (new tables)

### `knowledge_ingestion`

Run record: actor, status, source_id, source_content_revision_id, source_hash,
document_entity_id, request_id, idempotency_key, pipeline_version,
ontology_revision_marker, extraction_model / prompt_version (nullable),
budgets_json, stats_json, pause_reason (nullable), timestamps.

### `knowledge_candidate`

| Column | Notes |
| --- | --- |
| `candidate_key` | Stable within package; part of Claim identity |
| `kind` | assertion \| hypothesis \| recommendation \| question |
| `polarity` | positive \| negative |
| `epistemic_status` | active \| rejected \| superseded \| open \| answered |
| `derivation` | explicit \| normalized \| inferred |
| `claim_payload` | Normalized structure; may include SPO projections |
| `claim_text` | Normalized/original expression (required for Claim commits) |
| `source_span` | Locator / path / offsets |
| `source_context_path` | Structural ancestors — explanatory only |
| `state` | Processing state machine |
| `blockers_json` | `[{type, ref, detail}]` |
| `attempt_count` | |
| `resolution_json` | Bound ids, proposal ids |
| `committed_entity_id` | Claim entity when committed as Claim |
| `committed_statement_ids` | JSON list |

Unique `(ingestion_id, candidate_key)`.

### `knowledge_candidate_dependency`

`parent_candidate_id`, `child_candidate_id`, `dependency_kind`
(`requires_resolution` | `requires_commit` | `same_subject` | `generic`).

**V1 parent-ready rule (all kinds):** a parent satisfies a dependency only when
its processing state is `resolved_commit_eligible` or `committed`.
`discarded` / `failed` parents are terminal but **never** count as satisfied —
dependents are woken and re-evaluated, then typically remain blocked on an
explicit dependency blocker. Kind-specific readiness (e.g. `requires_commit`
demanding `committed` only) is deferred; do not invent parallel semantics in V1.

### `knowledge_ingestion_clarification`

Package-level clarification; optional links to
`write_clarification_request_id` / ontology semantic clarification id;
`clarification_key` (stable planner fingerprint); optional
`supersedes_clarification_id`; `impact_blocked_count`; answer payload.

### `knowledge_ingestion_effect`

| Column | Notes |
| --- | --- |
| `effect_key` | Stable within candidate, e.g. `claim:create`, `statement:makesClaim`, `statement:claimText`, `evidence:makesClaim` |
| `effect_type` | create_entity \| assert_statement \| add_evidence \| … |
| `operation_id` / `statement_id` / `entity_id` | |
| `status` | applied \| failed |

Unique `(ingestion_id, candidate_id, effect_key)`.

Operation idempotency keys are derived deterministically from
`(ingestion_id, candidate_id, effect_key)`.

Do **not** use `(candidate, effect_type)` alone — one Claim emits many
`assert_statement` effects.

---

## State machines

### Ingestion run

```text
accepted
  → extracting
  → resolving ⇄ awaiting_clarification
  → paused                    # budget_exhausted; resumable without answers
  → committing
  → completed
  → failed
```

- `continue_ingestion(ingestion_id, answers?)`
  - with answers: resolve clarifications, then resume agenda
  - without answers while `paused`: resume agenda only
- Dry-run: never `committing`; preview only; dry-run clarification handles
  cannot resume into execute (existing write-clarification rule)

### Candidate processing `state`

```text
extracted → actionable → blocked → resolved_commit_eligible → committed
                              ↘ discarded | failed
```

`epistemic_status` is orthogonal (semantic lifecycle), not a synonym of
processing `state`.

---

## Work agenda / fixpoint

```text
agenda = actionable candidates under attempt budget

while agenda and budgets_ok:
  item = pop()
  resolve(item)   # identity, ontology reuse, necessity-gated proposal, normalize
  if state changed: wake dependents

stop when:
  agenda empty
  OR only clarification/policy blockers remain
  OR budget exhausted → run status=paused
```

Budgets are guardrails. V1 splits them as:

- **Cumulative / durable:** `candidate.attempt_count` and
  `stats_json.resolution_cumulative` (LLM calls, proposals, attempts) — never
  reset by continuation.
- **Per execution slice:** `max_wall_ms`, `max_llm_calls`, `max_ontology_proposals`
  (and the slice attempt counter) restart on each explicit `resolve_ingestion` /
  `continue_ingestion` call **or** each worker turn (Milestone J). Pause means
  the slice exhausted its operational budget, not that the ingestion is
  permanently forbidden.

**Execution (reconciled with ADR-012 / ADR-013):** AtlasSynapse may continue
preparation and commit via the universal mutation engine and a single
PostgreSQL-backed worker. Consumers are **not** required to manually drive
every slice for reliability. `continue_ingestion` remains for clarification
answers and explicit resume; it is not the only progress mechanism.
Primary progress metrics: state transitions, blockers cleared, dependents
woken, and durable execution-plan status.

Post-resolve / continue status (Phase E):

- budget exhausted → `paused` / `budget_exhausted`
- open user-answerable clarifications → `awaiting_clarification`
- only external/non-answerable blockers → keep `resolving` (expose blockers)
- all non-discarded candidates `resolved_commit_eligible` → `ready_for_commit=true`
  (execute) or `would_complete=true` (dry-run); never enter `committing` in Phase E

---

## Clarifications

- Rank by `impact_blocked_count` (root ambiguity first) over the package
  dependency graph (transitive blocked descendants).
- Stable `clarification_key` unique per ingestion; planner reuses the same row
  for unchanged ambiguity and creates a new row (with lineage) when the
  fingerprint changes.
- Identity fingerprints use a canonicalized snapshot per offered entity:
  `entity_id` + `status` + sorted `class_keys` (no timestamps, prose, scores, or
  transient evidence wording). Same meaningful ambiguity → same key; materially
  changed identity options/state → new key (so a stale answered choice cannot
  permanently occupy the unique key).
- When a new identity clarification replaces a prior one for the same
  candidate/field, set `supersedes_clarification_id` to the prior row. If the
  prior was still `open`, mark it `superseded`. If it was already `answered`,
  leave it `answered` (never rewrite historical answers) but still link lineage.
- **V1 architecture:** do **not** manufacture a `WriteClarificationRequest` for
  ingestion identity ambiguity. That primitive freezes an `AssertStatementRequest`
  for mutation resume. Package identity clarifications live only in
  `knowledge_ingestion_clarification` and store a human decision
  (`chosen_entity` / `create_new` / `reject`) over candidates produced by
  `IdentityService`. The resolver revalidates on continue; Phase F revalidates
  again before any create/reuse write.
- Ontology semantic clarifications with a real
  `ontology_clarification_request_id` delegate to
  `ProposalService.answer_semantic_clarification`. Crash/retry reconciliation:
  if the package clarification is still `open` but the linked ontology handle is
  already answered/resolved/superseded, continuation marks the package row
  answered without replaying the one-shot ontology answer.
- `READY_TO_APPLY` ontology proposals are external governance blockers, not
  package questions. Apply via existing ontology APIs, then `continue_ingestion`.
- Package-local / structured policy choices → `knowledge_ingestion_clarification`.
- No parallel clarification framework.

Unknown term triage before ontology proposal:

```text
existing entity → alias → instance of existing class → literal/value
  → package-local concept → representable with current ontology
  → genuine reusable gap → OntologyProposal
```

---

## Commit recipes

Logical recipes still describe **what** to write (Statement vs Claim).
**How** they execute after Milestone I: each independently READY component is
compiled into one immutable ExecutionPlan and applied by the universal commit
applicator (ADR-012). Effect logs may remain as ingestion audit, but must not
define a second mutation philosophy.

### Domain assertion (positive, safe)

```text
assert_statement → add_evidence → (plan op) → MQ post_execute
```

### Claim (hypothesis / recommendation / question / fallback assertion)

```text
ensure Claim entity (identity = revision + candidate_key)
→ assert makesClaim (Document → Claim)
→ assert claimText (mandatory)
→ optional structured bindings (subject / predicateKey / object*)
→ assert epistemicKind, claimPolarity, claimStatus←epistemic_status, claimDerivation
→ optional aboutEntity
→ add_evidence (locator = source_span)
```

Component commit: independent dependency components become **separate atomic
changesets**. Blocked components remain staged. Ontology apply is never
automatic. Do not “retry one effect” with new semantic decisions after READY —
re-prepare if assumptions are stale.

---

## Retrieval invariant (correctness)

Default:

```text
search_memory(include_claims=false)
get_relevant_context(normal entity)
  excludes:
    Claim entities
    Claim-binding statements
    makesClaim statements
```

Opt-in:

```text
include_claims=true
  may return Claim entities and epistemic graph
```

Direct Claim lookup by id (get entity / context with `entity_id=claim`) may
return Claim structure.

**Generic search must not leak Claims** merely because lexical ranking hit
claimText. “Hit is a Claim” is not an exception for default search — only
explicit `include_claims` or direct Claim id access.

`claimPredicateKey` must never be compiled into a domain SPO by retrieval or
commit.

---

## API / MCP

```text
ingest_knowledge(...)
continue_ingestion(ingestion_id, answers?)
get_ingestion(ingestion_id, include_candidates?)
```

Agent surface: all three. No candidate CRUD, force-commit, or ontology internals.

---

## Implementation phases

| Phase | Deliverable |
| --- | --- |
| **A** | Claim ontology + retrieval exclusion + invariant tests (**first**) — **complete** on `feat/knowledge-ingestion-v1` |
| **B** | `knowledge_ingestion*` tables + effect log with `effect_key` |
| **C** | Structured extractor (YAML/JSON): kind, polarity, epistemic_status, claim_text, context_path, derivation |
| **D** | Agenda resolver (identity + ontology reuse + necessity-gated proposals) |
| **E** | Clarification planner + `continue_ingestion` (+ resume from `paused`) |
| **F** | Component commit recipes + evidence + effect resume |
| **G** | MCP tools + dogfood on strategy package |

---

## Test plan (must-pass)

1. Hypothesis Claim never appears as effective fact about subject under default search.
2. Default search does not return Claim entities via lexical leak; `include_claims=true` does.
3. Direct Claim id lookup returns Claim structure.
4. Rejected hypothesis → `claimStatus=rejected`, polarity unchanged; no domain triple.
5. Negative recommendation → polarity negative, status active; no positive domain fact.
6. Negative factual assertion → Claim(`epistemicKind=assertion`), not domain Statement; interior not asserted.
7. `claimPredicateKey` never causes domain predicate assert.
8. Two sources, same proposition → two Claims; rejecting one does not reject the other.
9. `claimText`-only question (no SPO) commits successfully.
10. `epistemic_status` from extraction drives `claimStatus`; path alone does not.
11. Idempotent ingest replay.
12. Component changeset atomicity: multi-effect candidate plans commit all-or-nothing;
    stale plans re-prepare rather than reinterpret.
13. Budget exhaustion → `paused`; resume via `continue_ingestion` and/or worker.
14. Dry-run: nothing persisted; cannot resume dry-run clarification into execute.
15. Independent component commits while another remains blocked.
16. Unknown phrase does not auto-create ontology without necessity.
17. Ordinary positive assertion still uses Statement path (no Claim).
18. MQ warnings can appear on commit responses.

---

## Explicitly out of V1

- Claim promotion to domain facts
- Proposition-level Claim clustering / global Claim identity
- Separate speech-act predicates
- Auto-apply ontology
- `assert_batch` commit path
- Package-wide giant transactions spanning unrelated blocked components
  (atomic **per READY changeset** is required)
- Distributed brokers / multi-worker platforms (single PG worker is in-scope
  via Milestone J; not “no async at all”)
- `attributedTo` speaker model
- Broad modal KR
- UI

---

## Related documents

- [architecture.md](architecture.md)
- [design-thesis.md](design-thesis.md)
- [memory-quality-v1.md](memory-quality-v1.md)
- [mcp-contract.md](mcp-contract.md)
- [invariants.md](invariants.md)
- [roadmap.md](roadmap.md) — Milestone H
