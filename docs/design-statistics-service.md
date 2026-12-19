# Design proposal — AtlasSynapse Statistics Service

**Status:** independent Statistics RC frozen for review. **Independent of the Learning contract release, mutation remediation, and mastery estimation.**  
**Date:** 2026-12-19  
**Production deploy:** not authorized. See [validation/milestone-statistics-rc-approval-gate.md](validation/milestone-statistics-rc-approval-gate.md).

This milestone introduces a generic, deterministic, read-only Statistics Service. Agents should be able to obtain a quantitative overview of AtlasSynapse without retrieving and counting individual records.

The service must stay independently implementable and deployable. It must not be bundled into Learning remediation or mastery-model work.

## Why this is a separate milestone

AtlasSynapse currently exposes record-level reads. Overview questions such as “how large is the graph?”, “how is it being used?”, and “how well is the service performing?” require clients to fetch and count. That does not scale, and it mixes knowledge semantics with telemetry.

Establishing usage analytics while the graph is still relatively small creates a baseline. Later growth can be compared with actual consumer use, not only with record counts.

## Existing architecture — inspection

Inspected before proposing new storage.

### Application boundary

HTTP and MCP are thin adapters over shared services. `create_app` mounts retrieval, entities, statements, provenance, ontology, operations, TimeEvents, Learning, feedback, and admin routers. MCP `tools/list` is filtered by `MCP_TOOL_SURFACE`; production remains `agent`.

There is no statistics router and no statistics MCP tool today.

### Knowledge and control-plane tables usable for live aggregates

| Domain | Physical sources |
| --- | --- |
| Entities | `entity` (`active` / `deprecated` / `merged`), `entity_type`, `entity_alias` |
| ULKM statements | `statement` (`asserted` / `superseded` / `retracted`); object is exactly one of entity / string / number / boolean / datetime / json |
| Ontology | `ontology_class`, `ontology_predicate`, revisions, domains/ranges, `ontology_proposal` |
| Provenance | `source`, `source_content_revision`, `statement_evidence`, `external_reference` |
| TimeEvents | `time_event` with precision `year` / `month` / `day` / `datetime` |
| Learning | `learning_scope`, `learning_scope_node`, `learning_enrollment`, `learning_item`, `learning_assessment`, `learning_assessment_result` |
| Operations | `operation_log`, `idempotency_record`, `execution_plan`, `notification`, `ingestion_batch`, `write_clarification_request` |
| Quality / review | `conflict`, `memory_quality_issue`, `ontology_proposal`, `agent_feedback` |
| LLM telemetry | `llm_call_log` |

Relationships are statements whose object is an entity. Attributes are statements whose object is a literal. Predicate `value_kind` is the ontology classification of that distinction.

### What already exists for usage and operations

| Source | What it captures | Gap |
| --- | --- | --- |
| `operation_log` | Mutation audit: actor, operation name, request/trace, status, timestamps, optional redacted payloads | Writes only. Reads are not operation-logged. |
| `idempotency_record` | Mutation retry identity | Not a consumer-usage series |
| `llm_call_log` | Provider-call telemetry | Internal review/provider calls, not consumer reads |
| JSON application logs | Process logs on stdout | Not a queryable metric catalogue |
| `ReadTimingMiddleware` | `X-Atlas-Server-Ms`; detailed `X-Atlas-Timings` only when `X-Debug-Timings: 1` | HTTP only; not persisted; MCP path not covered |
| Health routes | Liveness and migration readiness | Not throughput or latency distributions |
| Tunnel-client Prometheus | `http://127.0.0.1:8080/metrics` on the OpenAI tunnel | Connector/tunnel layer, not AtlasSynapse service semantics |
| Host telemetry agent | Platform resource metrics | Infrastructure, not knowledge or consumer operations |

Reads currently leave no durable consumer-usage record. Mutation volume can be approximated from `operation_log`, but that is audit, not a complete usage model: it omits reads, empty searches, returned-record counts, and interface identity.

Internal SQL queries must never be counted as consumer requests.

## Three domains

Keep these domains separate in definitions, storage, authorization, and responses.

### A. Knowledge statistics — what exists

Live, deterministic aggregates over current database state, plus carefully defined historical *event* series.

Candidate catalogue:

| Family | Metrics |
| --- | --- |
| Entities | total, active, deprecated, merged; distribution by class |
| ULKM statements | total, asserted/active, retracted, superseded |
| Relationships | counts by predicate, source class, target class; asserted vs historical |
| Attributes | counts by predicate, entity class, value type |
| Ontology | classes, predicates, deprecated vs current, used vs unused definitions, pending proposals |
| Provenance | sources, source documents / content revisions, evidence records, provenance coverage |
| Graph topology | isolated entities, connected entities, degree distributions |
| TimeEvents | counts, temporal distribution, precision |
| Learning | curricula/scopes, enrollments, learning items, assessments, mastery coverage |
| Operations | changesets/execution plans, statuses, committed mutations, notifications |
| Growth | creation, retraction, supersession, and other relevant *events* over time |

**Reconciliation.** ULKM statement totals must equal the sum of their logical classifications wherever those classifications partition the same population. Example:

```text
statement_total = asserted + superseded + retracted
```

Do not add relationship counts and attribute counts to statement totals if both are subsets of statements. Do not count a multi-class entity once per class in `entity_total`; class distribution is a separate breakdown and may exceed entity total when entities have multiple types.

**Logical vs physical.** `entity_total` is physical rows. `entity_active` is logical current identity. Merged rows remain physical records. State the rule in every metric definition.

**Historical event counts vs historical state counts.** Creation timestamps can support event series such as “entities created per day”. They cannot reconstruct historical state such as “how many statements were asserted on date D”. Retraction, supersession, merge, and later validity changes mean current status plus `created_at` is not a time machine. Historical state requires an explicit as-of model or stored snapshots. Until that exists, the service must label event series as events and refuse to present them as historical inventory.

### B. Usage analytics — how AtlasSynapse is consumed

Investigate lightweight instrumentation at the application service boundary, shared across MCP and HTTP.

Capture, where appropriate:

- timestamp
- authenticated actor and consumer identity
- interface, tool, or operation name
- read vs write classification
- execution outcome
- number of returned entities and statements
- empty search results
- explicit entity access, selectively
- correlation identifiers (`request_id`, `trace_id`)

Distinguish explicitly accessed entities from entities merely returned in search results or contextual expansion. A neighborhood expansion is not the same event as `GET /v1/entities/{id}`.

Do not count internal SQL queries as separate consumer requests.

Do not log:

- complete request and response payloads
- sensitive search content
- every individual statement returned by a retrieval operation

Usage analytics should eventually support knowledge utilization, consumer adoption, and retrieval effectiveness.

Rarely accessed knowledge must not automatically be classified as low-value knowledge. Access frequency is a usage signal, not a knowledge-quality score.

Idempotent mutation retries must not double-count committed writes. Correlate with `request_id` / idempotency identity. A retry that returns the stored response is one logical write, with a separate retry observation if needed.

Telemetry write failure must not fail the knowledge operation. Usage recording is best-effort after the consumer result is determined, outside the knowledge transaction where possible, or in a nested savepoint that cannot roll back the primary work.

### C. Operational telemetry — how well AtlasSynapse performs

Investigate:

- request throughput
- response latency distributions
- error rates
- operation execution duration
- worker activity and queue depth (`execution_plan` statuses, mutation worker loop)
- resource consumption where already available

Reuse existing observability: health routes, JSON logs, `operation_log` durations (`finished_at - started_at`), `llm_call_log`, HTTP timing headers, tunnel-client metrics, and host telemetry. Do not create a parallel APM product.

Application-level latency should be measured at the same service boundary as usage analytics so MCP and HTTP are comparable. Persist distributions or daily aggregates rather than every timing sample indefinitely, unless a short raw retention window is justified.

## Service architecture

Dedicated `StatisticsService` with reusable metric definitions and a small MCP surface. Suggested names, not fixed contracts:

- `get_statistics`
- `get_statistics_breakdown`
- `get_statistics_timeseries`

HTTP should call the same service. AtlasSynapse Explorer, ChatGPT, Trim, and future consumers must see the same metric semantics.

Proposed HTTP shape, also non-final:

- `POST /v1/statistics`
- `POST /v1/statistics/breakdown`
- `POST /v1/statistics/timeseries`

No arbitrary SQL execution through MCP. No LLM-generated metrics. Metric identifiers come from a published catalogue.

Every metric definition must document:

- definition
- logical vs physical records
- active vs historical state
- filters and grouping dimensions
- time semantics
- authorization scope
- data freshness

Responses should include the metric id, definition version, as-of timestamp, freshness, filters applied, and the numeric result. Breakdowns return grouped rows. Timeseries return ordered buckets with explicit bucket timezone (UTC).

Empty database behaviour: return zeros and empty breakdowns, not errors, unless the metric is undefined without a required filter.

## Authorization and privacy

Statistics reads use dedicated capabilities, not an expansion of `knowledge.read`:

- `statistics.knowledge.read` — inventory and composition
- `statistics.usage.read` — aggregate consumer usage
- `statistics.operations.read` — operational performance

Grant those capabilities explicitly to the ChatGPT actor. Actor-level usage breakdowns remain admin-only. Learner-specific Learning information stays on the existing learner authorization path.

Learning statistics that reveal a learner’s assessment activity remain under existing learner authorization: admin, `learner:{id}`, or a learning delegate. Global Learning counts can be capability-gated separately from per-learner progress.

Do not store telemetry or derived system statistics as ULKM knowledge statements.

## Storage and performance

1. Start with efficient live PostgreSQL aggregate queries for knowledge statistics.
2. Investigate existing telemetry before introducing new tables or infrastructure.
3. Add lightweight request telemetry with configurable retention, plus long-term daily aggregates.
4. Introduce caching, materialized views, or snapshots only where measured query cost justifies them.
5. Respect transactional boundaries and avoid duplicate counting during retries.
6. Telemetry failures must not prevent knowledge operations.

Suggested storage split:

| Data | Store | Freshness |
| --- | --- | --- |
| Knowledge statistics | live SQL aggregates | current committed state |
| Usage raw events | new operational table, not ULKM | near-real-time; short retention |
| Usage / ops daily aggregates | new operational table | previous UTC day complete; current day partial |
| Existing mutation audit | `operation_log` | already durable; reuse for write outcomes |
| Existing provider telemetry | `llm_call_log` | already durable |
| Host / tunnel metrics | existing Prometheus / telemetry agent | reuse; do not copy into ULKM |

Raw usage retention should be configurable. Daily aggregates can be retained longer. Search text is not stored.

Reconciliation jobs should compare catalogue totals with independent `COUNT(*)` checks and report mismatches. That is an operational check, not an LLM judgement.

## Implementation plan

Implementation was authorized on 2026-12-19. Production deploy remains a separate gate.

| Phase | Work | Deploy independently? |
| --- | --- | --- |
| 0 | Owner review of this proposal and metric catalogue | no code |
| 1 | Knowledge statistics service + HTTP reads + reconciliation tests | yes |
| 2 | MCP statistics tools on an authorized surface | yes, after HTTP |
| 3 | Shared MCP/HTTP usage instrumentation, best-effort, redacted | yes |
| 4 | Daily aggregates, retention, usage queries | yes |
| 5 | Operational telemetry views over existing logs/metrics, plus worker queue depth | yes |

Phase 1 can ship without usage tables. Usage analytics should still be designed now so a baseline can start while the graph is small.

Capture a knowledge-statistics baseline at the start of Phase 1 implementation. That baseline is operational measurement, not a production behaviour change.

## Out of scope until separately approved

- Deploying any Statistics Service code
- Changing Learning mastery estimation
- Classifying rarely read knowledge as low value
- Logging payloads or search text
- Materialized views before measurement
- Writing statistics into the knowledge graph
- Clean-break MCP/HTTP surfaces

## Open decisions for owner review

- Final tool and route names
- Dedicated statistics capabilities are implemented; `knowledge.read` is not expanded
- Aggregate usage uses `statistics.usage.read`; actor-level breakdowns remain admin-only
- Raw telemetry retention period
- Whether explicit entity-access capture is enabled by default
- Whether historical *state* snapshots are in the first implementation or deferred
