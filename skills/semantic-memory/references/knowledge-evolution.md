# Correction vs change vs conflict

These are different knowledge-management situations. Do **not** route all of
them through supersession.

| Situation | Meaning | Agent workflow (Option B) |
| --- | --- | --- |
| **Mistaken record** | The stored statement was never an accurate report of the world (wrong value, wrong dates, wrong object). | `stage_changes` `supersedes` on that `previous_statement_id` (history kept). Or `retracts` if it should not remain as current knowledge. |
| **World changed** | The prior statement was true for an interval; a later state is different. | Prefer a **new** statement with non-overlapping `valid_from` / `valid_to`. If the prior open-ended interval should end, a supersede may set an accurate `valid_to` — knowing this **supersedes** the prior row (see below). Do not use correction to erase a still-true past interval’s meaning. |
| **Contradictory sources** | Two reports disagree; neither is known to be a recording error. | Preserve both as distinct assertions (or Claims when speech-acts). Do **not** arbitrarily supersede one into the other. Overlapping cardinality-one writes may record `conflict_ids`; both statements remain asserted. |

If a compatibility catalog still lists `correct_statement` / `assert_statement`,
those names map onto the same semantics; prefer the plan path.

## Why this matters

Supersession always replaces the previous statement (lifecycle →
`SUPERSEDED`) and creates a new asserted successor. That preserves an auditable
history, but **only the successor is active** — the prior statement is no longer
an active effective fact, even when you only intended to close `valid_to`.

Implications for agents:

- Closing an open-ended interval via supersession is still a replacement, not
  an in-place edit. The corrected validity lives on the **new** statement.
- After such a write, verify with `get_timeline` (or relevant retrieval) rather
  than assuming every earlier statement remains active.
- Prefer a fresh temporally bounded statement for the new world state when that
  better matches “was true then, different now,” and use supersession for
  `valid_to` only when you intentionally replace the open-ended record.

Using supersession to overwrite object/value as if the past never held
is wrong when the prior interval was genuinely true.

Non-overlapping validity windows do **not** create cardinality conflicts
(implemented behavior). Overlapping cardinality-one statements can both stay
asserted with open conflict metadata.

## Conflicts on the Option B / agent surface (contract limit)

- Plan commit results may include conflict metadata when the engine records it.
- `find_conflicts` is **advanced** (not in the Option B catalog).
- `resolve_conflict` / `dismiss_conflict` are HTTP APIs; they are **not**
  assistant write tools on this surface.
