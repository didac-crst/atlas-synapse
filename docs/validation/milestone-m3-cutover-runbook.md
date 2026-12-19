# Milestone M3 — Production cutover runbook

**Status:** Rehearsed on isolated clone · **M4 NOT AUTHORIZED**  
**Rehearsal report:** [milestone-m3-rehearsal-report.json](milestone-m3-rehearsal-report.json)  
**Script:** `scripts/m3_cutover_rehearsal.sh`

This runbook is the proposed production procedure. **Do not execute against production until explicit owner GO at M4.**

---

## Baseline (recorded)

| Item | Value |
| --- | --- |
| Verified backup | `/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z` |
| Dump | `atlas_synapse-20261218T192431Z.dump` |
| Prod alembic (live read-only + dump) | `f8a9b0c1d2e3` |
| Target alembic | `l1a2b3c4d5e6` |
| Prod entities / statements | 1334 / 6017 |
| App image (rollback) | `satellite-atlas-synapse:local` @ `sha256:7bfbd794d69abcf1390c11056cd93151fd88374cf00cb3f4836797f2e44c0ce6` |
| Image tarball | `satellite-atlas-synapse-local-20261218T192431Z.tar.gz` (~89 MB) |
| Topology | API `atlas-synapse-api`; MCP `atlas-synapse-mcp-run-*`; DB `satellite-postgres-timescale` / `atlas_synapse` |

---

## Go / no-go checkpoints

| # | Checkpoint | GO criteria | NO-GO |
| --- | --- | --- | --- |
| G0 | Owner authorization | Explicit written GO for M4 | Absent → **stop** |
| G1 | Final backup | Fresh dump after write-freeze; restore-verify match | Unverified dump |
| G2 | Migration rehearsal | Clone migrate `f8a9b0c1d2e3`→`l1a2b3c4d5e6`; content hashes intact | Hash divergence |
| G3 | Rollback ready | Pre-migrate DB snapshot + previous app image loadable | Missing artifact |
| G4 | Smoke on clone | ULKM + TimeEvents + Learning + PCA import | Any smoke FAIL |
| G5 | Open findings | Owner accepted M1 dual-engine + M2 B7 | Unaccepted blockers |
| G6 | Maintenance window | Writers frozen; worker drained | Active mutations |

**Completing G1–G6 without G0 does not authorize cutover.**

---

## Cutover sequence (production — authorized only)

Owner correction (post-M3 review): **do not start the new application against an unmigrated database.**

1. **Announce** maintenance window.  
2. **Freeze writers** (tunnel/agents/MCP write tools); confirm quiescence; **drain mutation worker**.  
3. **Final backup** of live `atlas_synapse` on timescale; restore-verify on scratch DB.  
4. **Record** alembic, entity/statement content hashes, ontology keys, image digest.  
5. **Load/stage** the candidate application image (do not start API/MCP against old schema yet).  
6. **Migrate** `alembic upgrade head` on production DB only after G0–G3.  
7. **Start** candidate API, MCP, and mutation worker against the migrated DB.  
8. **Governed Learning ontology** apply (propose+apply) if not already present.  
9. **Smoke:** real MCP + HTTP routes; TimeEvent; Learning; notifications; synthetic cleanup.  
10. **Unfreeze** writers; monitor ops/notifications/MCP errors.  

**Post-unfreeze rollback** that restores a pre-cutover DB **discards writes accepted after unfreeze**. That is an explicit recovery decision (R3), not an ordinary rollback step.  

---

## Rollback boundaries

| Boundary | Action | When |
| --- | --- | --- |
| **R1 — Before migrate** | Abort; restore writers; no DB change | Fail G1–G3 |
| **R2 — After migrate, before unfreeze** | Restore pre-migrate DB dump **and** previous app image; do not unfreeze | Smoke fail / hash fail |
| **R3 — After unfreeze** | Freeze again; assess; prefer forward fix. DB restore to pre-cutover **loses post-unfreeze writes** — require explicit owner acceptance of data loss before R2 | Data corruption / dual-write disaster |

**Rule:** Never unfreeze writers onto a partial upgrade. Never start the new app on the old schema. App rollback without DB restore is insufficient if migrations already applied.

### DB restore (rehearsed)

```bash
# Clone-only rehearsal pattern — adapt host/role for timescale under owner GO
pg_restore -d <target> --clean --if-exists <final-or-pre-migrate.dump>
# Verify alembic + entity/statement sha256 manifests match recorded baseline
```

### App restore (artifact present; not executed on prod)

```bash
docker load < satellite-atlas-synapse-local-20261218T192431Z.tar.gz
# Recreate API/MCP containers on previous image tag/digest
```

---

## Rehearsal evidence (clone)

| Check | Result |
| --- | --- |
| Pre-existing entity/statement/ext-ref/evidence SHA-256 | PASS (unchanged across migrate) |
| Migration to `l1a2b3c4d5e6` | PASS |
| Learning ontology via governed propose+apply | PASS (33→38 classes; 54→58 predicates; ULKM hashes unchanged) |
| ULKM prepare/commit smoke | PASS (~0.38 s) |
| TimeEvent + Learning scope | PASS |
| Durable PCA catalog import | PASS (~8.5 s, 73 knowledge entities) |
| DB rollback to `f8a9b0c1d2e3` with hash match | PASS |
| Previous app image tarball present | PASS |

Production database and production containers were **not** modified.
