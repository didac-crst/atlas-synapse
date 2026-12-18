# Production baseline (corrected 2026-12-18)

## Critical correction

An earlier inventory mistakenly inspected the **local Compose scrap Postgres**
(`atlas-synapse-postgres-1` / database `semantic_memory`), which had been emptied
by integration-test Alembic upgrades. **That is not the live knowledge graph.**

ChatGPT independently confirmed via MCP that production still holds recent data.
Host-side read-only inspection against the **actual** MCP/API database confirms:

| Metric | Value |
| --- | --- |
| Entities | **1334** |
| Statements | **6017** |
| Alembic | `f8a9b0c1d2e3` |
| Sample | Dec 18 architectural recommendation entities present |

## Live topology (authoritative)

| Component | Identity |
| --- | --- |
| MCP container | `atlas-synapse-mcp-run-3e2579399e89` |
| API container | `atlas-synapse-api` (`10.10.0.12:5060`) |
| Image | `satellite-atlas-synapse:local` (built ~2026-12-01; code ≈ `13fb600`) |
| Compose | `docker-compose.satellite.yml` + `atlas-synapse.env` + secrets |
| Network | `satellite-databases` |
| Postgres | **`satellite-postgres-timescale`** (`timescale/timescaledb:latest-pg16`) |
| Host publish | `0.0.0.0:2040→5432` |
| Database | **`atlas_synapse`** |
| App role | `atlas_synapse_app` |
| Admin role | `satellite_admin` |
| Data dir | `/srv/satellite/data/postgres-timescale/pgdata` |

### Not production

| Component | Role |
| --- | --- |
| `atlas-synapse-postgres-1` | Local `docker-compose.yml` scrap instance |
| DB `semantic_memory` | Empty/divergent after test upgrades |
| DB `semantic_memory_test` | Allowlisted automated-test database only |

## Emergency backup (2026-12-18) — VERIFIED

| Field | Value |
| --- | --- |
| Stamp | `20261218T192431Z` |
| Local | `/srv/satellite/backups/atlas-synapse/manual-20261218T192431Z/` |
| NAS | `/mnt/inter-nas/atlas-core/atlas-synapse-backups/manual-20261218T192431Z/` |
| Dump | `atlas_synapse-20261218T192431Z.dump` (custom format, ~4.5 MiB) |
| Dump SHA-256 | `e747238d70ef24992cceedb23da68bb824996be3fe5d1f5f167c5f593937d313` |
| Globals | `globals-20261218T192431Z.sql` |
| Image archive | `satellite-atlas-synapse-local-20261218T192431Z.tar.gz` (~85 MiB) |
| Restore verify | All counted tables matched; recent entity ids matched; alembic matched |
| October dumps | **Preserved untouched** under `/srv/satellite/backups/atlas-synapse/` |

See `MANIFEST.json` and `restore-verify.json` in the backup directories.

**No production restore, migration, or schema reset was performed.**

## Git refs (context)

| Ref | Tip / note |
| --- | --- |
| `main` | Behind production image |
| Running image code | ≈ `fix/ontology-observations-reliability` @ `13fb600` |
| `next` | Integration branch (I+J); **not deployed** |
| Production DB migrations | Head `f8a9b0c1d2e3` (KI) — not the `next` execution_plan head |

## Safeguards added

- `semantic_memory.db_safety` fail-closed allowlist: tests may only use
  `semantic_memory_test`.
- Forbidden: DB `atlas_synapse`, host `satellite-postgres-timescale`, port `2040`,
  usernames `atlas_synapse_app` / `satellite_admin`.
- Pytest sets `ATLAS_SYNAPSE_TEST_MODE=1`; Alembic refuses non-allowlisted URLs in that mode.
- Local Compose Postgres role `semantic_memory_test` for isolated test DB access
  (`scripts/ensure_local_test_db.sh`).
- Production `atlas_synapse`: `REVOKE CONNECT … FROM PUBLIC` applied on
  `satellite-postgres-timescale` (app + admin retain CONNECT; verified
  `public_connect=false`, live entity count unchanged).

## Backups (Satellite IT-Ops — not AtlasSynapse)

Reuse `/srv/satellite/ops/postgres-backup` (daily logical dumps including
`atlas_synapse` → `/mnt/it-ops/...`). Do **not** add an app-specific backup
service. IT-Ops backlog: `ops/postgres-backup/docs/backlog.md`.
