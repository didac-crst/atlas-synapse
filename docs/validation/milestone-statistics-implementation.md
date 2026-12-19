# Statistics Service — implementation report

**Date:** 2026-12-19  
**Authorization:** implementation of Statistics Service, usage analytics, and operational telemetry  
**Production deploy:** **not authorized**  
**Compatibility mode:** production remains `MCP_TOOL_SURFACE=agent`, `HTTP_WRITE_SURFACE=legacy`, catalogue **48** until an authorized deploy

## Implemented in the workspace

- Live PostgreSQL knowledge statistics with a published metric catalogue
- HTTP: `POST /v1/statistics`, `/breakdown`, `/timeseries`, `/catalogue`
- MCP: `get_statistics`, `get_statistics_breakdown`, `get_statistics_timeseries`
- Dedicated capabilities, granted explicitly rather than by expanding `knowledge.read`:
  - `statistics.knowledge.read`
  - `statistics.usage.read`
  - `statistics.operations.read`
- ChatGPT grant: `STATISTICS_GRANT_ACTOR_KEYS=["chatgpt"]`, migrate/startup grant, and migration `p1a2b3c4d5e6`
- Actor-level usage breakdowns remain `admin`
- Learner-specific Learning reads remain on the existing learner authorization path; statistics expose only global Learning counts
- Usage instrumentation at the HTTP and MCP service boundary
- Retry vs logical write distinction via `idempotency_key`
- Scheduled daily aggregation and 30-day raw retention
- Dropped-event counters
- Undefined ratios returned as `null`
- Migration `n1a2b3c4d5e6` → `o1a2b3c4d5e6` → `p1a2b3c4d5e6`

## Telemetry verification

| Check | Result |
| --- | --- |
| HTTP and MCP double-count | MCP stdio talks to services directly, not through HTTP. One consumer call records one interface event. |
| Attempts vs logical writes | `usage.request.write` counts attempts; `usage.write.logical` counts the first successful write for an idempotency key; `usage.request.retry` counts retries |
| Telemetry isolation | Recording uses an independent session; failures increment `ops.telemetry.dropped` and never fail knowledge operations |
| Retention and aggregation | Implemented and scheduled in the API process; also run from the mutation worker loop when that process is present |
| Idempotent aggregation | Maintenance rebuilds daily aggregates from remaining raw events, then deletes raw UTC days older than retention |
| Completeness | `ops.telemetry.recorded` and `ops.telemetry.dropped` |
| Latency | HTTP and MCP both measure boundary wall time until the consumer response body is ready |
| Undefined ratios | coverage, error rate, and average latency return `null` when the denominator is empty |
| `get_entity` | Exists, **advanced-only**, not on the agent surface. Explicit access is also recorded for `GET /v1/entities/{id}` and agent `get_relevant_context` with `entity_id`. Neighborhood expansion is excluded. |
| Historical inventory snapshots | Deferred; remain on the roadmap |
| Metric selection | A request for one metric computes only that scalar and its required intermediates |

## Agent catalogue after deploy

51 tools. Option B remains unauthorized at 25 tools.

## Production

Production was not migrated or restarted. After an authorized deploy, ChatGPT needs the three statistics capabilities, which this revision grants explicitly, and a connector refresh to discover the three new tools.
