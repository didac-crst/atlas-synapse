# Learning MCP agent-surface exposure

**Date:** 2026-12-19  
**Clean-break cutover:** **NOT AUTHORIZED**  
**Surfaces preserved:** `MCP_TOOL_SURFACE=agent`, `HTTP_WRITE_SURFACE=legacy`

## Prepare/commit

Learning mutations use the universal prepare/commit engine. They do **not**
use a separate mutation path.

1. MCP Learning tools are thin façades over `LearningService`.
2. `LearningService` prepares `LEARNING_APPLY` actions.
3. `MutationPlanService.submit_prepared(..., CommitPolicy.AUTO)` freezes
   authorization assumptions, auto-commits when READY, and applies via
   decision-free `LearningApplyEngine`.
4. Same-key retries replay the committed `execution_plan` instead of minting
   a second assessment or scope.

`stage_changes` still has no Learning operation fields. ChatGPT uses the
dedicated Learning tools; those tools already commit atomically through
prepare/commit.

## Authorization

Learner-scoped reads/writes require `admin`, actor `learner:{entity_id}`, or
a key listed in `LEARNING_DELEGATE_ACTOR_KEYS`.

Production ChatGPT actor `chatgpt` has knowledge/ontology capabilities and
**not** `admin`. After this deploy:

```text
LEARNING_DELEGATE_ACTOR_KEYS=["chatgpt"]
```

`atlas-explorer-cleanup` remains denied for Didac learner resources.
Curriculum authoring still requires `knowledge.write` only.

## Verification before deploy

| Gate | Result |
| --- | --- |
| Full pytest | **583 passed** |
| Agent catalog | 47 tools; 16 Learning tools typed; `actor_key` omitted |
| Option B catalog | still 22; Learning tools absent |
| Cross-learner deny | PASS |
| ChatGPT delegate enroll/assess/read | PASS (test DB) |
| Assessment idempotent replay | PASS; history count unchanged |
| Correction append-only + replay | PASS |
| LEARNING_APPLY AUTO commit | PASS |

## Production deploy

| Item | Value |
| --- | --- |
| Image | `satellite-atlas-synapse:local` @ `sha256:8da18f5a8a9030c2b96bc4b335eb81cd784da5483357320184cb901f79ebc6e5` |
| Rollback image | `satellite-atlas-synapse:rollback-compat-c49d486` @ `sha256:431fab0929abce761973ac3ab4d4246fd9e9834e8d88beccd0297ee20d472b17` |
| Alembic | `l1a2b3c4d5e6` (unchanged; no migration) |
| API / MCP / worker | new image |
| MCP `tools/list` | **47**; includes `assert_statement`, `stage_changes`, `record_learning_assessment` |
| `list_learning_scopes` | PASS (`[]`) |
| ChatGPT `list_learning_items` / `list_learning_assessments` for Didac | PASS (empty) |
| Non-delegate learner read | denied |
| Knowledge counts | 1337 entities / 6019 statements; Learning tables still empty |

No production Learning writes were performed. ChatGPT must refresh the
AtlasSynapse connector to discover the 47-tool catalog.

## Not done

- Clean-break / Option B surfaces
- Removal of legacy write tools
- Git commit of this workspace change
