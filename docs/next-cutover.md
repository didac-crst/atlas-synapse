# Milestone M — integrated validation and production cutover

Applies when Milestones I–L (as scoped for first cutover) are green on branch
`next` and a production database clone. See [next-architecture.md](next-architecture.md).

## Priorities

1. Data integrity  
2. Architectural correctness  
3. MCP functional compatibility  
4. Performance  
5. Availability (downtime allowed)

## Preconditions

- [ ] Automated suite green on CI and on an isolated **production DB clone**
- [ ] PCA benchmark / acceptance cases documented in [next-pca-benchmark.md](next-pca-benchmark.md)
- [ ] Rollback artifact identified (previous container image)
- [ ] Backup **restore drill** completed on scratch instance
- [ ] Write-freeze procedure documented (disable tunnel/agents / maintenance mode)

## Cutover sequence (required order)

1. Announce maintenance window.  
2. **Freeze all normal writers**; confirm quiescence (no in-flight mutations;
   drain worker).  
3. **Take the final production backup** and verify it restores.  
   Do **not** take the final backup while writers are still active — otherwise
   rollback can lose mutations made between backup and freeze.  
4. Apply Alembic migrations; deploy the `next`-derived artifact.  
5. Controlled smoke tests with unmistakable synthetic entities; run cleanup.  
6. Re-enable writers.  
7. Monitor operation/notification failures and MCP errors.

## Failure

Before accepting new production mutations: redeploy previous artifact and
**restore the final backup** if needed. Do not unfreeze writers onto a partial
upgrade.

## Non-goals

- Dual mutation engines in production  
- Long-lived feature flags for the old execute path  
- Zero-downtime requirement
