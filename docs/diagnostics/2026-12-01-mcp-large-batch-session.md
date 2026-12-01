# Diagnostic report — MCP large-batch failure (2026-12-01)

**Scope:** Diagnosis and evidence only. No production code changes, no DB
mutations, no container restarts during collection.

**Subject:** Cognagora architecture batch dry-run via ChatGPT Secure MCP Tunnel
(~150 entities + ~1,034 statements = 1,184 operations).

---

## 1. Verdict (confirmed)

| Layer | Finding |
| --- | --- |
| **Root cause** | **Confirmed:** OpenAI Secure MCP Tunnel rejected the MCP *response* with HTTP **413** because the payload exceeded the **10 484 760 byte (10 MiB)** tunnel limit. |
| AtlasSynapse `assert_batch` | The corrected dry-run **completed successfully** inside AtlasSynapse (`status=succeeded`, `dry_run=true`, `created=1184`). |
| Knowledge integrity | **No Cognagora V3 knowledge persisted** (dry-run rollback held). |
| “Session terminated” | **Consequence:** after the 413, tunnel-client shut down the stdio MCP child and the **systemd unit stopped**. Subsequent ChatGPT calls hit a dead tunnel session. |
| Application OOM / DB crash | **Not observed** for this incident (no OOMKilled; Timescale DB reachable; API healthy). |

The user’s response-amplification hypothesis is **confirmed as the trigger**. Execution time was elevated (~61 s) but the dry-run finished; the failure mode that killed the connector was **response transmission through the tunnel**, not an incomplete DB transaction.

---

## 2. Observed facts (with evidence)

### 2.1 Timeline (CET)

| Time (CET) | Event |
| --- | --- |
| 12:12:46–12:13:47 | Dry-run **v1** (`…000001` / `cognagora-evolution3-preview-v1`): AtlasSynapse finished; compact failed response (~1 KB). |
| 12:15:40–12:16:42 | Dry-run **v2** (`…000003` / `cognagora-evolution3-preview-v2`): AtlasSynapse finished **succeeded**, 1184 created items; response payload large. |
| 12:16:46 | Tunnel-client ERROR: `unexpected status 413: request_body_too_large` … `exceeds 10485760 byte limit`. |
| 12:16:46 | `stdio MCP command failed; requesting tunnel-client shutdown` → MCP exit 130 → **unit deactivated**. |
| After | ChatGPT `get_relevant_context` → `McpServerError: Session terminated`. Tool discovery may still appear client-side while invocations fail. |

Source: `journalctl -u atlas-synapse-tunnel-client.service` and `operation_log`.

Exact 413 log line:

```text
failed to post response to control plane
error: controlplane responder: unexpected status 413: request_body_too_large:
Tunnel request or response payload exceeds 10485760 byte limit
mitigation: send a smaller MCP request body and avoid large inline payloads
```

### 2.2 `operation_log` (authoritative app outcome)

| Idempotency key | request_id | App status | Batch status | dry_run | created | rejected | Duration | req_bytes* | resp_bytes* |
| --- | --- | --- | --- | --- | --- | --- | --- | ---: | ---: |
| `cognagora-evolution3-preview-v1` | `…000001` | success | **failed** | true | 0 | 2 | ~61 s | 27 560 | **968** |
| `cognagora-evolution3-preview-v2` | `…000003` | success | **succeeded** | true | **1184** | 0 | ~62 s | 27 560 | **987 971** |
| `cognagora-evolution3-commit-v2` | `…000004` | — | — | — | — | — | — | — | **no row** |

\* `pg_column_size` on JSONB = **compressed on-disk size**, not wire JSON size. Wire MCP payload is larger and is further **duplicated** (`content[].text` + `structuredContent` in `stdio.py`).

Comparison: prior successful 515-op commit `cognagora-evolution2-commit` → resp_bytes ≈ 388 803 (compressed), delivered successfully earlier the same day.

### 2.3 Persistence / atomicity

| Check | Result |
| --- | --- |
| Entities `Cognagora V3%` | **0** |
| Document title matching Sovereign…2026-12-01 | **0** |
| Commit idempotency key in `operation_log` | **Absent** |
| Project entity `269cfb80-…` | Present (`Cognagora`) |
| Dry-run knowledge writes | Rolled back as designed |

### 2.4 Infrastructure at investigation time (after incident)

| Component | State |
| --- | --- |
| `atlas-synapse-api` | Up ~4 weeks, **healthy**; `/health/live` OK |
| DB | `satellite-postgres-timescale:5432/atlas_synapse` — **reachable** |
| Orphan `atlas-synapse-postgres-1` | Exited since 2026-10-28 (unused; not the live DB) |
| `atlas-synapse-tunnel-client.service` | **inactive** since 12:16:46 CET (stopped after 413 cascade) |
| MCP `compose run` container | None running |
| Host memory | ~7.9 Gi total, swap in use; **no dmesg OOM** tied to this event |
| API OOMKilled / RestartCount | false / 0 |

---

## 3. Causal chain

```text
assert_batch dry_run (1184 successes)
  → full per-item STANDARD projections (entity/statement objects)
  → MCP encodes result twice (text + structuredContent)
  → tunnel-client posts response to OpenAI control plane
  → 413 Request Entity Too Large (> 10 MiB tunnel cap)
  → ChatGPT sees opaque “tool failed internally”
  → tunnel-client tears down stdio MCP and exits
  → later tools: Session terminated
```

Rejected dry-run (v1) stayed tiny (~1 KB response) → under the limit → connector survived. Successful large dry-run (v2) amplified the response → breached the tunnel cap.

---

## 4. Code / architecture notes (no changes made)

- **No batch size cap** in `AssertBatchRequest`.
- Dry-run uses nested savepoint + full rollback of knowledge; still writes `operation_log` (observed).
- Response includes full objects per item; batch path does not offer a compact mode.
- MCP stdio doubles payload (`content` + `structuredContent`).
- Tunnel profile has **no** application-level response-size guard before post.
- Per-item DB work is heavy (helps explain ~60 s), but **not** what killed the session once the handler finished.

---

## 5. Ranked hypotheses vs evidence

| Hypothesis | Priority going in | After evidence |
| --- | --- | --- |
| Excessive response size / tunnel limit | High | **Confirmed root cause** (413 + 10 MiB) |
| MCP session invalidation | High | **Confirmed secondary effect** (tunnel-client stopped) |
| Excessive execution time | High | Contributing latency (~61 s) but dry-run **completed** |
| Memory exhaustion | Medium | **Not supported** for this incident |

---

## 6. Answers to investigation questions

1. **Root cause:** Tunnel **10 MiB** response limit breached after a successful large `assert_batch` dry-run; opaque client error + session death followed.
2. **Supporting evidence:** tunnel journal 413; `operation_log` v2 success with ~988 KB compressed response and 1184 created; no V3 entities; tunnel unit inactive.
3. **Data integrity:** **Unaffected** for V3 (dry-run only; commit never recorded).
4. **Is AtlasSynapse operational?** **API + DB yes.** **ChatGPT MCP path no** until tunnel-client is restarted (approval required).
5. **Reproducible outside ChatGPT?** Not run in this pass. Strongly expected: any MCP client behind the same tunnel posting a >10 MiB tools/call result would 413; direct HTTP/`compose run` MCP without the tunnel would likely succeed for the same dry-run.
6. **Can the session recover?** Not automatically. Need a **fresh tunnel-client process** (and ChatGPT reconnect). Refreshing the connector alone cannot revive a stopped systemd unit.
7. **Max reliably tested batch (production, today):** **515 ops** succeeded end-to-end through the tunnel earlier; **1184 ops** succeeded in-app but **failed on the tunnel response path**. Exact threshold between 515 and 1184 not measured.
8. **Observability gaps:** AtlasSynapse `request_id` / idempotency keys **not** present in tunnel logs; API docker logs lack structured `assert_batch` / `response_bytes` lines for correlation; `pg_column_size` understates wire size.
9. **Immediate mitigation (ops, pending approval):** Restart `atlas-synapse-tunnel-client.service`; reconnect ChatGPT; **do not** re-send the 1184-op dry-run until compact responses or size limits exist; temporary smaller batches if business-critical (accepts loss of whole-batch atomicity).
10. **Permanent improvements (evaluate, do not implement yet):** Compact `assert_batch` return mode (counts + ids + error samples); hard/soft response-size budget aligned to 10 MiB; avoid dual full payloads on MCP; optional streaming/async job + status; batch size guidance; correlate tunnel cmd ids with `operation_log`; metrics for response bytes.

---

## 7. Explicit non-actions taken

- No production code change  
- No DB writes/deletes  
- No tunnel/API restart during evidence collection  
- No Cognagora V3 re-ingest  
- No synthetic reproduction yet (staging/dev recommended next)

---

## 8. Recommended next step (needs approval)

**Restore availability:** `sudo systemctl start atlas-synapse-tunnel-client.service` (or `restart`), confirm active, then ask ChatGPT to reconnect and run a lightweight `search_memory` / `get_relevant_context` on Cognagora.

**Do not** re-attempt the 1 184-op dry-run through the tunnel until a compact response path or size guard is designed and reviewed.

---

## 9. Remediation status (implementation)

Compact `assert_batch` responses are implemented in-tree:

- Default `response_mode=compact`; MCP description documents provisional dry-run IDs
- Internal budget `MCP_RESPONSE_BUDGET_BYTES` default **8 MiB** (below tunnel 10 MiB)
- Auto full→compact→bounded; never flips `status` on size alone
- Acceptance tests include the synthetic **1 184**-op size-class regression

**Cognagora V3 commit remains pending** until this path is deployed, tunnel restarted,
and verified (compact dry-run + commit under budget; subsequent MCP read OK).
