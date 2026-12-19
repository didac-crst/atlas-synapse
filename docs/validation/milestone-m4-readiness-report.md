# Milestone M4 — Production readiness report

**Date:** 2026-12-18  
**Gate:** Readiness only — **SUPERSEDED by owner NO-GO**  
**Production cutover:** **NOT AUTHORIZED (NO-GO)**

Owner reviewed M1–M3 and withheld GO. Remediation track:
[milestone-m-owner-decisions-2026-12-18.md](milestone-m-owner-decisions-2026-12-18.md) ·
[milestone-m-option-b-remediation-plan.md](milestone-m-option-b-remediation-plan.md)

Blockers before any future GO: **Option B mutation clean-break**, **B7 minimum**, **immutable RC**, **M3b app deploy rehearsal** (incl. PG role equivalence).

This document does **not** authorize deployment, live migration, production ontology mutation, or pointer change.

---

## 1. Exact revision and migration head

| Item | Value |
| --- | --- |
| Git revision (validation baseline) | `649e8c903f6a2f21992115c81ed948722ccf811e` |
| Working tree | Contains M1–M3 validation artifacts and L remediation not yet committed |
| Target migration head | `l1a2b3c4d5e6` |
| Production alembic (live, read-only) | `f8a9b0c1d2e3` |
| Production app image (running) | `satellite-atlas-synapse:local` @ `sha256:7bfbd794d69abcf1390c11056cd93151fd88374cf00cb3f4836797f2e44c0ce6` |

**Before any authorized cutover:** commit/tag the exact deployable revision and re-run M1 suite + M3 clone rehearsal on that tag.

---

## 2. Test and benchmark matrix

| Gate | Result | Artifact |
| --- | --- | --- |
| M1 system regression | **PASS WITH FINDINGS** — 521 passed | [milestone-m1-report.md](milestone-m1-report.md) |
| M1 mutation inventory | Dual engines documented | [milestone-m1-mutation-inventory.md](milestone-m1-mutation-inventory.md) |
| M2 B/W/N + ops + authz | **PASS WITH FINDINGS** — 67 + 23 evidence tests | [milestone-m2-report.md](milestone-m2-report.md) |
| M3 cutover rehearsal | **PASS** | [milestone-m3-report.md](milestone-m3-report.md) |
| B1 hierarchy | PASS | unit + clone lineage |
| B2–B6, B8–B10, W1–W3, N1 | PASS (see M2) | |
| B7 personal knowledge on source update | **NOT_IMPLEMENTED** | needs owner waiver |
| PCA import on M3 clone | PASS (~8.5 s, 73 entities) | M3 JSON |

---

## 3. Outstanding defects and limitations

| ID | Severity | Notes |
| --- | --- | --- |
| Dual mutation engines | **Architectural** | Legacy MCP `create_entity` / `assert_statement` / ontology apply / provenance / feedback still MutationRunner |
| B7 | Acceptance gap | Explicit source update preserving personal knowledge not implemented |
| Knowledge ingestion Phase F | Deferred | No live domain commit path |
| History-preserving Learning merge | Deferred (owner) | Reject-only |
| Claim promotion | Deferred (owner) | |
| Whole-import atomicity | Documented | Entity batches ≠ Learning tree single txn |
| Uncommitted working tree | Process | Must freeze deployable Git tag before GO |

---

## 4. Legacy mutation coverage

**Not closed.** Prepare/commit covers Learning, TimeEvents, stage/commit, worker, and default `assert_batch` bridge. Primary assistant single-fact writes and ontology apply remain on MutationRunner. See inventory for full surface map.

Owner must either (a) authorize bridging legacy paths, (b) explicitly accept MutationRunner as constrained legacy façade with deprecation schedule, or (c) block cutover.

---

## 5. MCP compatibility

| Check | Result |
| --- | --- |
| MCP contract suites in M1 | PASS |
| Compact `assert_batch` summary under prepare/commit | Fixed in M1 |
| Production assistants on `create_entity` / `assert_statement` | Contracts unchanged; engine remains MutationRunner |

---

## 6. Data integrity reconciliation

| Check | Result |
| --- | --- |
| Dump vs live counts | Match (1334 / 6017 @ `f8a9b0c1d2e3`) |
| Clone post-migrate content hashes | Pre-existing ULKM rows unchanged |
| Rollback restore hashes | Match pre-migrate baseline |

---

## 7. Backup and rollback evidence

| Artifact | Evidence |
| --- | --- |
| Verified backup | `manual-20261218T192431Z` MANIFEST status VERIFIED |
| DB rollback drill | PASS on clone sibling |
| App image tarball | Present (~89 MB) |
| Runbook | [milestone-m3-cutover-runbook.md](milestone-m3-cutover-runbook.md) |

---

## 8. Proposed production cutover procedure

Follow [milestone-m3-cutover-runbook.md](milestone-m3-cutover-runbook.md) only after:

1. Explicit owner **GO** (this report alone is insufficient).  
2. Deployable Git tag frozen and re-validated.  
3. Owner decision on dual-engine finding and B7.  
4. Fresh final backup after write-freeze.

---

## 9. Authorization gate

```text
M4 PRODUCTION CUTOVER: NOT AUTHORIZED
```

Awaiting explicit owner approval. No production deployment, ontology mutation, live database migration, or production pointer change will be performed by this agent without that approval.
