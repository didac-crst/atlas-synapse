# Shadow-mode mastery — RC validation

**Date:** 2026-12-19  
**Parent production revision:** `ceb1caa11d29fa7381f8e34abf27e46ad6325db0`  
**Implementation revision:** `14efb0413e664218aec462a5ae385bdfd77bef81`  
**Branch:** `rc/mastery-shadow-2026-12-19`  
**Tag:** annotated `rc-mastery-shadow-2026-12-19` on the freeze-identity commit  
**Production deploy:** not authorized  
**Authoritative estimator:** `v1_ema_replay` unchanged  
**Clean-break:** unauthorized

## Scope

Read-only shadow estimation beside EMA. No new tables. Historical evidence is interpreted, not rewritten. Agent catalogue remains 51 tools.

## Implementation

| Item | Result |
| --- | --- |
| Evidence contract `learning-evidence-v1` | JSONB-compatible; unknown stays unknown |
| Shadow policies | `shadow-likelihood-v0` (quasi-binomial), independent-binomial comparator, beta-binomial \(\rho=0.20\) labelled uncalibrated |
| Read interface | `get_learning_mastery_as_of` optional `estimation_policy_version` / `compare_shadow` |
| Legacy response | Unchanged when shadow fields are omitted |
| `replay_mastery` / `current_mastery` / readiness | Unchanged |
| Agent instructions | Capture contract documented; invented metadata forbidden |

## Tests

Full suite on the implementation tree: **658 passed**.

Covered: no evidence; correct/incorrect; guessing and slip; repeated questions; independent observations in one session; correlated rubric criteria; fractional scores without counts; missing metadata; temporal discounting; corrections and as-of replay; determinism; authorization; growing history performance.

## Production-clone comparison

Clone: `atlas_synapse_mastery_shadow_clone`, templated from `atlas_synapse_statistics_successor_clone`. Production Learning counts remain 2 assessments / 4 results / 43 items. Scores: `0.6250`, `1.0000`, `1.0000`, `0.0000`.

| Observed | EMA | Shadow v0 mean | SD | \(P(m \ge 0.8)\) |
| --- | ---: | ---: | ---: | ---: |
| Architecture `5/8` | 0.6250 | 0.5416 | 0.2492 | 0.1847 |
| MCQ Q1 correct | 1.0000 | 0.6001 | 0.2711 | 0.2959 |
| MCQ Q2 correct | 1.0000 | 0.6001 | 0.2711 | 0.2959 |
| MCQ Q3 incorrect | 0.0000 | 0.3331 | 0.2359 | 0.0401 |

Architecture rubric comparators on the same clone:

| Policy | Mean | SD | \(P(m \ge 0.8)\) |
| --- | ---: | ---: | ---: |
| Quasi-binomial (`shadow-likelihood-v0`) | 0.5416 | 0.2492 | 0.1847 |
| Independent binomial | 0.6000 | 0.1478 | 0.0857 |
| Beta-binomial \(\rho=0.20\) | 0.5600 | 0.1986 | 0.1222 |

EMA treats one correct MCQ as certain mastery `1.0000`. Shadow mean is about `0.6001` with design-derived guess `0.25` from four recorded options. EMA treats the incorrect MCQ as mastery `0.0000`. Shadow mean is `0.3331`. Historical architecture evidence recovered four rubric criterion scores and counts `5/8`. Difficulty remains unknown. Architecture cluster identity remains unknown because no question key was captured.

Uncalibrated assumptions used: uniform prior, half-life 90 days, slip `0`, unknown-guess fallback `0`, illustrative threshold `0.8`. None of these is a calibrated production value.

## Compatibility

Shadow reads do not persist mastery. Readiness remains the EMA calculation. Compatibility mode is unchanged.
