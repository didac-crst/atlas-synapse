# Milestone M — system validation and cutover

**Status:** M1–M3 reviewed · **M4 NO-GO** · remediation track open (Option B + B7 + RC + deploy rehearsal)  
**Owner decisions:** [milestone-m-owner-decisions-2026-12-18.md](milestone-m-owner-decisions-2026-12-18.md)  
**Depends on:** Milestone L **CLOSED**  
**Architecture / feature set:** **FROZEN**  
**Production deploy:** **NOT AUTHORIZED** until explicit owner approval at **M4**

Completing M1–M3 does **not** authorize production. M4 requires a separate owner GO.

No new functional domains or architectural redesigns.

---

## Four acceptance gates

| Gate | Name | Outcome |
| --- | --- | --- |
| **M1** | System regression and compatibility | PASS / FAIL report |
| **M2** | Operational reliability and security | PASS / FAIL + B/W/N matrix |
| **M3** | Production cutover rehearsal | Runbook + go/no-go checkpoints |
| **M4** | Production cutover | **NOT AUTHORIZED** — readiness report only until owner GO |

---

## Strengthened requirements (owner)

| Area | Requirement |
| --- | --- |
| Mutation coverage | Every existing write path uses the universal engine — not only new capabilities |
| Backward compatibility | Existing MCP consumers/tools (assistants on production contracts) |
| Security | Permissions across ULKM, Learning, TimeEvents, operations, notifications |
| Data integrity | Complete pre-existing content comparison (not count-only) |
| Rollback | Restore previous **application version** and **database state** |

Deferred (explicit): history-preserving Learning merges; question-level Claim promotion.

---

## M1 — System regression and compatibility

1. Clean, isolated, reproducible test databases; eliminate shared test-state pollution  
2. Complete regression suite  
3. Inventory every mutation path (MCP, HTTP, entity/statement corrections, ontology, ingestion, Learning, TimeEvents, operations)  
4. Verify universal prepare/commit coverage; list bypasses / parallel engines  
5. MCP tool contract / backward compatibility  
6. Mixed ULKM + TimeEvents + Learning atomic changesets  
7. Full rollback after injected failures  

**Deliverable:** [milestone-m1-report.md](milestone-m1-report.md)

---

## M2 — Operational reliability and security

1. Complete B1–B10, W1–W3, N1+ individually (no silent waivers)  
2. Worker crash, lease expiry, ambiguous timeout, concurrent commit, operation recovery, notification atomicity  
3. Initiating actor / recipient / acknowledgement authorization  
4. Learner-scoped authz and delegated assistant access  
5. Stale plans, revoked permissions, conflicting writes  
6. Performance notes without premature optimization  

**Deliverable:** `milestone-m2-report.md`

---

## M3 — Production cutover rehearsal

1. Fresh verified production backup → isolated clone  
2. Record production app version, migration lineage, ontology state, deterministic data manifests  
3. Full migration from actual production baseline  
4. Generic Learning ontology via governed mechanisms (clone only)  
5. Verify entities, statements, provenance, source revisions, external refs, operational data  
6. Complete content hashes vs intended deltas  
7. MCP + HTTP against migrated clone; durable PCA import; TimeEvents; Learning; cross-domain  
8. Failure + restore of previous app version **and** DB state  
9. Concrete cutover runbook with go/no-go checkpoints and rollback boundaries  

**Deliverable:** `milestone-m3-cutover-runbook.md` + rehearsal report

---

## M4 — Production cutover (**NOT AUTHORIZED**)

After M1–M3: final production readiness report only:

- Exact Git revision and migration head  
- Complete test and benchmark matrix  
- Outstanding defects and limitations  
- Legacy mutation coverage  
- MCP compatibility  
- Data integrity reconciliation  
- Backup and rollback evidence  
- Proposed cutover procedure  

**Stop at the production authorization gate.**  
No production deployment, ontology mutation, live migration, or pointer change without explicit owner approval.

---

## Forbidden during M

- Production deploy / ontology mutation / live DB migration / pointer change  
- New tables, functional domains, or architectural redesigns  
- Silent B/W/N waivers  

---

## Principles under test

- One canonical semantic backbone  
- Independent functional domains  
- One universal mutation lifecycle  
- Durable asynchronous operations  
- Historical traceability  
- Integrity before availability  
