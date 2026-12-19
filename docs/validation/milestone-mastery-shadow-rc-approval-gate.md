# Shadow-mode mastery — production approval gate

**Date:** 2026-12-19  
**Decision required:** deploy or hold  
**Default:** **NO-GO** until explicit owner authorization

## Candidate

Shadow-mode RC tag `rc-mastery-shadow-2026-12-19`, implementation `14efb0413e664218aec462a5ae385bdfd77bef81`, based on production `ceb1caa`. No schema migration. Catalogue remains 51. EMA remains authoritative.

## What a later deploy would change

- Read-only shadow comparison on `get_learning_mastery_as_of`
- Agent instructions for `learning-evidence-v1` capture on future assessments
- No rewrite of historical evidence
- No change to `replay_mastery`, `current_mastery`, or readiness

## What remains unauthorized

- Production mastery replacement
- Clean-break / Option B
- Treating shadow estimates as readiness
- Selecting calibrated half-life, slip, or rubric correlation

## Hold conditions already satisfied for RC freeze

- Full pytest
- Clone comparison against existing PCA assessments
- Legacy read compatibility
- Authorization checks

Production deploy still requires a separate explicit GO.
