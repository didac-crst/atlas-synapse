# M3 follow-up — PostgreSQL rehearsal vs production compatibility

**Date:** 2026-12-18  
**Status:** Recorded gap (owner M3 concern A)

| Attribute | Rehearsal (`atlas-synapse-postgres-1`) | Production (`satellite-postgres-timescale`) |
| --- | --- | --- |
| PostgreSQL | **16.14** (Debian) | **16.14** (Alpine/musl) |
| Extensions observed | `plpgsql` 1.0 | `plpgsql` 1.0 |
| App DB role | `semantic_memory` (**superuser**) | `atlas_synapse_app` (**non-superuser**) |
| Admin role | n/a (same login is superuser) | `satellite_admin` (superuser) |
| Hosting | Local scrap compose | Timescale image bind-mount volume |

## Assessment

- **Major version match (16.14)** — schema migration rehearsal on scrap is directionally valid for Alembic DDL.
- **Role/permission mismatch** — production app runs as non-superuser; scrap rehearsal used a superuser. Final deploy rehearsal must use production-equivalent grants (`atlas_synapse_app`-like) against a timescale-hosted clone or a role-restricted local role.
- **libc/musl difference** — low risk for our SQL migrations; note for opaque extensions if any are added later.
- **Timescale branding** — no Timescale-specific extension currently loaded on the production DB (only `plpgsql`). Name is historical for the host image/volume.

## Required before GO

1. Rehearse migrate + app start with a **non-superuser** role matching production grants.  
2. Prefer a clone on `satellite-postgres-timescale` (isolated DB name, never `atlas_synapse`) for final M3b, or recreate equivalent roles/grants on scrap.  
3. Document any GRANT differences discovered during that rehearsal.
