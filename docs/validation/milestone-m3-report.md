# Milestone M3 — Production cutover rehearsal

**Date:** 2026-12-18  
**Git:** `649e8c903f6a2f21992115c81ed948722ccf811e`  
**Clone DB:** `atlas_synapse_m3_cutover_clone` on `atlas-synapse-postgres-1`  
**Gate result:** **PASS**  
**Production:** **NOT AUTHORIZED** — no live migrate, ontology mutation, or pointer change

---

## 1. Verdict

Isolated restore of the verified production backup, full migration from `f8a9b0c1d2e3` → `l1a2b3c4d5e6`, content-hash reconciliation, Learning ontology seeding, cross-domain smokes, PCA import, and DB+app rollback evidence all **PASS**.

Runbook: [milestone-m3-cutover-runbook.md](milestone-m3-cutover-runbook.md)  
JSON: [milestone-m3-rehearsal-report.json](milestone-m3-rehearsal-report.json)

---

## 2. Baseline

| Source | Alembic | Entities | Statements |
| --- | ---: | ---: | ---: |
| Live prod (read-only) | `f8a9b0c1d2e3` | 1334 | 6017 |
| Verified dump restore into clone | `f8a9b0c1d2e3` | 1334 | 6017 |
| After migrate (pre-smoke) | `l1a2b3c4d5e6` | 1334 | 6017 |

Backup: `manual-20261218T192431Z` (status VERIFIED).

---

## 3. Content integrity (not count-only)

SHA-256 over complete ordered rows for entities, statements, external references, and statement evidence:

| Manifest | Pre-migrate == post-migrate |
| --- | --- |
| entity | **match** |
| statement | **match** |
| external_reference | **match** |
| statement_evidence | **match** |

Intended deltas after ontology + smoke: Learning classes/predicates added; synthetic ULKM/TimeEvent/Learning/PCA rows only on clone.

---

## 4. Functional exercise on migrated clone

| Exercise | Result |
| --- | --- |
| Governed Learning ontology | PASS |
| ULKM prepare/commit | PASS |
| TimeEvent upsert | PASS |
| Learning scope create | PASS |
| Durable PCA CSV import | PASS (~8.5 s) |

HTTP/MCP against production endpoints was **not** pointed at the clone (clone is local scrap Postgres). Service-layer APIs identical to HTTP/MCP tool bodies were exercised. Live MCP against production remains out of scope until M4 GO.

---

## 5. Rollback drill

| Drill | Result |
| --- | --- |
| Restore pre-migrate `pg_dump` → sibling DB | PASS — alembic `f8a9b0c1d2e3`, entity/statement hashes match pre-migrate |
| Previous application image tarball present | PASS (~89 MB) |
| Production container restart / image swap | **Not executed** (would be production-adjacent) |

---

## 6. Carried findings into M4 readiness

1. M1 dual mutation engines (MutationRunner vs prepare/commit) — owner decision still required.  
2. M2 B7 personal-knowledge preservation on source update — NOT_IMPLEMENTED / needs waiver.  
3. Feature freeze: no new domains.

---

## 7. Gate decision

**M3: PASS** — cutover rehearsal complete on clone; runbook ready.

**Next:** M4 production readiness report only.  
**M4 cutover remains NOT AUTHORIZED until explicit owner GO.**
