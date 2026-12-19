# Learning evidence contract `learning-evidence-v1`

Shadow-mode estimation reads this contract from existing JSONB `evidence`. Historical rows are not rewritten.

Store structured fields on `learning_assessment_result.evidence`. A nested `learning_evidence` object is accepted; top-level keys remain compatible.

| Field | Meaning |
| --- | --- |
| `contract_version` | `learning-evidence-v1` when the recorder used this contract |
| `question_key` | Stable question identifier for repeat detection |
| `question_version` | Distinguishes revised questions |
| `observation_kind` | `binary`, `constructed`, `rubric`, `fractional_unstructured`, `unscored` |
| `cluster_key` | Explicit evidence-cluster identity |
| `option_count` | Multiple-choice option count; may derive a labelled guessing assumption |
| `guess_probability` | Explicit guessing metadata |
| `slip_probability` | Explicit slip metadata |
| `rubric.achieved` / `rubric.max` / `rubric.criteria` | Granular rubric evidence |
| `difficulty` | Captured difficulty; unused until calibrated |
| `cognitive_level` | Competence diversity metadata |

Unknown values stay absent. Do not invent difficulty, guessing, slip, or correlation coefficients.

Historical assessments without these keys remain valid. The parser may recover question identity, option count, and rubric counts from existing assessment/result JSON when those facts were already stored. Recovered values are labelled by provenance. Missing facts stay unknown.
