# Owner decisions — Option B follow-up (2026-12-18)

**M4:** NOT AUTHORIZED (NO-GO)

## Classification decisions

| Topic | Decision |
| --- | --- |
| Ontology propose / challenge / answer-clarification | **Separate draft-review workflow** — durable, authorized, auditable; no prepare/commit unless authoritative state changes |
| Ontology **apply** | **Universal prepare/commit** — canonical ontology mutation |
| Feedback report / ack / resolve-status | **Operational workflow** — does not change knowledge |
| Feedback-triggered correction / retract / conflict fix | **Must use prepare/commit** |
| Trim write access | **Unconfirmed from repo alone** — must verify runtime (see trim note) |

## Mutation parity rules (mandatory)

1. **Prepare decides; commit verifies and atomically applies.**  
2. Invalid canonical assertions (domain/range/value-kind/cardinality-ONE conflicts) **block before READY**.  
3. Conflicting evidence may be retained only via an **explicit governed representation** — never quiet dual-assert + conflict row.  
4. MQ inspection must **not** introduce semantic decisions or expand committed ops during commit apply. Diagnostics only, after COMMITTED if needed.  
5. Clarification answers may produce a **new** prepared plan; they must never mutate an immutable READY plan.  
6. One universal mutation engine ≠ every DB write: notifications, review comments, feedback status remain separate transactional workflows.

## Feedback endpoint classification

| Endpoint | Classification |
| --- | --- |
| `POST /v1/feedback/` / MCP `report_feedback` | Operational (create feedback row) |
| `GET /v1/feedback/` / get by id | Operational read |
| `POST /v1/feedback/resolve` | Operational (status: acknowledged/resolved/dismissed) — does not mutate statements |
| Any future path that corrects/retracts/asserts from feedback | Governed prepare/commit |

## Ontology endpoint classification

| Endpoint | Classification |
| --- | --- |
| `propose_*`, `challenge_ontology_review`, `answer_semantic_clarification` | Draft-review control plane (keep authorized/audited; migrate off MutationRunner as *independent write engine* onto review workflow persistence) |
| `apply_ontology_proposal` | **Governed** — prepare/commit apply ops |

## Architectural reminder

Authoritative knowledge changes never bypass prepare/commit. Operational records need not go through the semantic mutation engine.

## ChatGPT connector (owner-verified)

Legacy tools exposed; `stage_changes` / `commit_changes` **not** exposed to this session.

Host root cause: running MCP image dated **2026-12-01** advertises 22 agent tools; workspace has 31 including prepare/commit. See [milestone-m-chatgpt-connector-blocker.md](milestone-m-chatgpt-connector-blocker.md).

Blocks consumer-migration-complete, not Phase 1 engine work. Do not remove legacy tools until image refresh + discovery/invocation proven.
