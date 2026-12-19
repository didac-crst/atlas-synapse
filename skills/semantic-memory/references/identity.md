# Identity resolution

## Rules

- AtlasSynapse owns MATCH / CREATE / CLARIFY. Agents do not “resolve then assert”
  with guessed IDs.
- Prefer known `entity_id` when the session already established it.
- Otherwise pass `EntityInput`: `canonical_name` + `class_key` (and aliases /
  external refs when available).
- On a BLOCKED `stage_changes` with `AMBIGUOUS_ENTITY`, call `get_changeset`,
  present the candidates, and wait. Resume with a **new** `stage_changes` using
  the chosen `subject_entity_id` / `object_entity_id`, or
  `force_create_subject` / `force_create_object` when the user asked to create
  a distinct entity. READY plans are immutable.
- If a compatibility catalog still exposes `answer_identity_clarification`,
  that tool remains valid for that session; Option B does not advertise it.
- No silent entity merges. Merges are advanced, explicit plan operations.

## Ambiguity

Treat same-name different people/orgs as distinct until clarified. Do not
assert conflicting facts onto a guessed entity.
