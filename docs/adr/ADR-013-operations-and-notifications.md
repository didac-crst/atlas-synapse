# ADR-013: Durable operations and notifications

Status: accepted (design locked on branch `next`; implementation pending)

## Context

Large mutations must not depend on an open MCP connection for their entire
lifetime. Consumers also must not be solely responsible for remembering to poll
whether work succeeded. Operation outcome and “what needs attention” are related
but distinct.

## Decision

### Operations

1. Durable **execution plans / jobs** live in PostgreSQL (control plane).
2. States are distinct: **`ACCEPTED` ≠ `READY` ≠ `COMMITTED`** (also
   `PREPARING`, `BLOCKED`, `STALE`, `FAILED`, `DISCARDED`, etc.).
3. **One** background mutation worker, PostgreSQL-backed. No Redis, Kafka,
   RabbitMQ, or distributed orchestration in the initial design. Increase
   concurrency only when measurements justify it.
4. Async submission returns an operation/changeset id immediately for large
   work; small auto mutations may prepare+commit in-request.
5. Worker crash, app restart, abandoned leases, and MCP disconnect must leave
   recoverable, observable state. Retries after timeout must not duplicate
   mutations (idempotent stage/commit keys).
6. Suggested MCP surface: `stage_changes`, `get_changeset` (or `get_operation`),
   `list_changesets`, `commit_changes`, `discard_changes` — with
   `retry_after_seconds` where useful.

### Notifications

1. A persistent **notification inbox** (control plane, not ULKM) records what
   still needs attention across sessions.
2. MCP: `get_notifications`, `acknowledge_notifications`.
3. Producers include mutation completion/failure, and later TimeEvents /
   Learning / governance signals.
4. **Commit success status and its completion notification are written in the
   same database transaction as the knowledge (and extension) mutation.**
5. Push/webhooks and external Pub/Sub are **out of scope** for the initial
   milestone. Polling + inbox are required.
6. Notifications distinguish:
   - `initiated_by` — actor that started the operation;
   - `recipient` — who should be informed (e.g. owner principal / shared
     personal inbox), independent of which assistant submitted the work;
   - `acknowledged_by` — who acknowledged.
   Authorized assistants (e.g. Trim) must be able to read the owner’s inbox
   even when Cursor or ChatGPT initiated the operation.

Consumers should be instructed to drain the inbox; AtlasSynapse retains unread
notifications regardless of connection lifetime.

## Consequences

- Operations answer: “What is AtlasSynapse doing / what was the outcome?”
- Notifications answer: “What still requires attention?”
- Trim/ChatGPT briefings can compose inbox + TimeEvents + learning queue later
  without a message bus.

## Related

- [ADR-012](ADR-012-universal-prepare-commit.md)
- [next-architecture.md](../next-architecture.md)
