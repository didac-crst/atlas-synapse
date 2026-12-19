"""B7: source-managed supersession — evidence is not authority."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.models import ActorType, Statement
from semantic_memory.models.enums import (
    CommitPolicy,
    ExecutionPlanStatus,
    StatementStatus,
)
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    PlanAddEvidenceIntent,
    PlanEnsureSourceIntent,
    PlanEntityIntent,
    PlanStatementIntent,
    PlanSupersedeIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.mutation_plan.source_authority import (
    AUTHORITY_KIND_EXCLUSIVE,
    authority_metadata,
    merge_authority_into_metadata,
    read_source_authority,
)


def _ensure_writer(session: Session, key: str = "writer") -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key=key, actor_type=ActorType.AGENT)
    )


def _ensure_source(
    svc: MutationPlanService, *, external_id: str, actor_key: str = "writer"
) -> uuid.UUID:
    view = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key=actor_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            sources=[
                PlanEnsureSourceIntent(
                    client_item_id="src",
                    source_system="b7-test",
                    external_id=external_id,
                    title=f"Source {external_id}",
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED, view
    return view.client_id_map["src"]


def _assert_managed(
    svc: MutationPlanService,
    *,
    source_id: uuid.UUID,
    value: str,
    name: str | None = None,
    actor_key: str = "writer",
) -> tuple[uuid.UUID, uuid.UUID]:
    doc_name = name or f"B7 Managed Doc {uuid.uuid4().hex[:8]}"
    view = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key=actor_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=doc_name,
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string=value,
                    metadata=authority_metadata(managing_source_id=source_id),
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED, view
    return view.client_id_map["e"], view.client_id_map["s1"]


def test_b7_authorized_source_managed_update(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"auth-{uuid.uuid4().hex[:8]}")
    _entity_id, stmt_id = _assert_managed(svc, source_id=source_id, value="original")

    updated = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="updated-by-source",
                )
            ],
        )
    )
    assert updated.status == ExecutionPlanStatus.COMMITTED, updated
    prev = db_session.get(Statement, stmt_id)
    assert prev is not None and prev.status == StatementStatus.SUPERSEDED.value
    new_id = updated.client_id_map["corr"]
    new_row = db_session.get(Statement, new_id)
    assert new_row is not None
    assert new_row.object_string == "updated-by-source"
    auth = read_source_authority(new_row)
    assert auth is not None
    assert auth.managing_source_id == source_id
    assert auth.kind == AUTHORITY_KIND_EXCLUSIVE


def test_b7_unauthorized_source_rejected(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    owner = _ensure_source(svc, external_id=f"owner-{uuid.uuid4().hex[:8]}")
    other = _ensure_source(svc, external_id=f"other-{uuid.uuid4().hex[:8]}")
    _e, stmt_id = _assert_managed(svc, source_id=owner, value="owned")

    denied = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=other,
                    object_string="hijack",
                )
            ],
        )
    )
    assert denied.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_AUTHORITY_DENIED" for b in denied.blockers)
    row = db_session.get(Statement, stmt_id)
    assert row is not None and row.status == StatementStatus.ASSERTED.value


def test_b7_evidence_only_does_not_confer_authority(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"ev-{uuid.uuid4().hex[:8]}")

    created = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"B7 Ev Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="independent-with-evidence",
                )
            ],
            evidence=[
                PlanAddEvidenceIntent(
                    client_item_id="ev1",
                    statement_client_item_id="s1",
                    source_id=source_id,
                    excerpt="from source",
                )
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    stmt_id = created.client_id_map["s1"]
    assert read_source_authority(db_session.get(Statement, stmt_id)) is None

    denied = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="should-fail",
                )
            ],
        )
    )
    assert denied.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_AUTHORITY_MISSING" for b in denied.blockers)


def test_b7_independent_assertion_intact_after_source_update(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"ind-{uuid.uuid4().hex[:8]}")

    indie = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"B7 Indie {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="indie",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="independent-fact",
                )
            ],
        )
    )
    assert indie.status == ExecutionPlanStatus.COMMITTED
    indie_id = indie.client_id_map["indie"]
    entity_id = indie.client_id_map["e"]

    # Separate managed assertion on a different document (cannot claim indie).
    _assert_managed(svc, source_id=source_id, value="managed")
    row = db_session.get(Statement, indie_id)
    assert row is not None
    assert row.status == StatementStatus.ASSERTED.value
    assert row.object_string == "independent-fact"
    assert row.subject_entity_id == entity_id


def test_b7_shared_authority_blocks(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"share-{uuid.uuid4().hex[:8]}")
    _e, stmt_id = _assert_managed(svc, source_id=source_id, value="exclusive")

    row = db_session.get(Statement, stmt_id)
    assert row is not None
    row.metadata_json = merge_authority_into_metadata(
        row.metadata_json, managing_source_id=source_id, kind="shared"
    )
    db_session.flush()

    denied = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="nope",
                )
            ],
        )
    )
    assert denied.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_AUTHORITY_AMBIGUOUS" for b in denied.blockers)


def test_b7_revoked_authority_between_prepare_and_commit(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"rev-{uuid.uuid4().hex[:8]}")
    _e, stmt_id = _assert_managed(svc, source_id=source_id, value="before-revoke")

    prepared = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="after-revoke",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY

    row = db_session.get(Statement, stmt_id)
    assert row is not None
    row.metadata_json = {}  # revoke authority
    db_session.flush()

    result = svc.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert result.status == ExecutionPlanStatus.STALE
    db_session.refresh(row)
    assert row.status == StatementStatus.ASSERTED.value


def test_b7_idempotent_retry_source_managed(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"idem-{uuid.uuid4().hex[:8]}")
    _e, stmt_id = _assert_managed(svc, source_id=source_id, value="v1")
    idem = str(uuid.uuid4())
    req = PrepareConstructedRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=idem,
        commit_policy=CommitPolicy.AUTO,
        supersedes=[
            PlanSupersedeIntent(
                client_item_id="corr",
                previous_statement_id=stmt_id,
                source_id=source_id,
                object_string="v2",
            )
        ],
    )
    first = svc.prepare_constructed(req)
    second = svc.prepare_constructed(req.model_copy(update={"request_id": uuid.uuid4()}))
    assert first.status == ExecutionPlanStatus.COMMITTED
    assert second.status == ExecutionPlanStatus.COMMITTED
    assert first.plan_id == second.plan_id


def test_b7_concurrent_source_managed_one_committed(engine) -> None:
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        _ensure_writer(setup)
        svc = MutationPlanService(setup)
        source_id = _ensure_source(svc, external_id=f"race-{uuid.uuid4().hex[:8]}")
        _e, stmt_id = _assert_managed(svc, source_id=source_id, value="race-original")
        setup.commit()
    finally:
        setup.close()

    statuses: list[str] = []
    lock = threading.Lock()

    def _once(label: str) -> None:
        session = SessionLocal()
        try:
            result = MutationPlanService(session).prepare_constructed(
                PrepareConstructedRequest(
                    actor_key="writer",
                    request_id=uuid.uuid4(),
                    idempotency_key=str(uuid.uuid4()),
                    commit_policy=CommitPolicy.AUTO,
                    supersedes=[
                        PlanSupersedeIntent(
                            client_item_id=f"c-{label}",
                            previous_statement_id=stmt_id,
                            source_id=source_id,
                            object_string=f"race-{label}",
                        )
                    ],
                )
            )
            session.commit()
            with lock:
                statuses.append(result.status.value)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_once, "a"), pool.submit(_once, "b")]
        for future in as_completed(futures):
            future.result()

    assert statuses.count(ExecutionPlanStatus.COMMITTED.value) == 1
    assert len(statuses) == 2


def test_b7_forged_source_authority_metadata_rejected(db_session: Session) -> None:
    """Claimed source_authority without actor↔source permission is rejected."""
    _ensure_writer(db_session, "owner")
    _ensure_writer(db_session, "intruder")
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(
        svc, external_id=f"forge-{uuid.uuid4().hex[:8]}", actor_key="owner"
    )

    forged = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="intruder",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"B7 Forge {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="forged-ownership",
                    metadata=authority_metadata(managing_source_id=source_id),
                )
            ],
        )
    )
    assert forged.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_PERMISSION_DENIED" for b in forged.blockers)


def test_b7_unauthorized_initial_ownership_and_update(db_session: Session) -> None:
    _ensure_writer(db_session, "owner")
    _ensure_writer(db_session, "intruder")
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(
        svc, external_id=f"own-{uuid.uuid4().hex[:8]}", actor_key="owner"
    )
    _e, stmt_id = _assert_managed(
        svc, source_id=source_id, value="owned", actor_key="owner"
    )

    denied = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="intruder",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="stolen",
                )
            ],
        )
    )
    assert denied.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_PERMISSION_DENIED" for b in denied.blockers)


def test_b7_ordinary_supersede_blocked_on_exclusive_authority(db_session: Session) -> None:
    """Ordinary supersede without source_id cannot strip exclusive ownership."""
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"strip-{uuid.uuid4().hex[:8]}")
    _e, stmt_id = _assert_managed(svc, source_id=source_id, value="managed")

    blocked = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    object_string="ordinary-correct",
                    metadata=authority_metadata(managing_source_id=source_id),
                )
            ],
        )
    )
    assert blocked.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_AUTHORITY_REQUIRED" for b in blocked.blockers)
    row = db_session.get(Statement, stmt_id)
    assert row is not None
    assert row.status == StatementStatus.ASSERTED.value
    assert read_source_authority(row) is not None


def test_b7_ordinary_supersede_unmanaged_still_allowed(db_session: Session) -> None:
    """Unmanaged statements remain mutable via ordinary supersede."""
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    created = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"B7 Unmanaged {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="before",
                )
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    stmt_id = created.client_id_map["s1"]
    updated = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    object_string="after",
                )
            ],
        )
    )
    assert updated.status == ExecutionPlanStatus.COMMITTED, updated
    new_row = db_session.get(Statement, updated.client_id_map["corr"])
    assert new_row is not None
    assert new_row.object_string == "after"
    assert read_source_authority(new_row) is None


def test_b7_knowledge_writer_cannot_self_grant_authorized_actors(
    db_session: Session,
) -> None:
    """A non-manager cannot add itself to authorized_actor_ids via ENSURE_SOURCE."""
    from semantic_memory.models.provenance import Source

    _ensure_writer(db_session, "owner")
    _ensure_writer(db_session, "intruder")
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(
        svc, external_id=f"grant-{uuid.uuid4().hex[:8]}", actor_key="owner"
    )
    intruder = ActorService(db_session).require_active_actor("intruder")
    denied = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="intruder",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            sources=[
                PlanEnsureSourceIntent(
                    client_item_id="src",
                    source_id=source_id,
                    metadata={"authorized_actor_ids": [str(intruder.id)]},
                )
            ],
        )
    )
    assert denied.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "SOURCE_PERMISSION_DENIED" for b in denied.blockers)
    source = db_session.get(Source, source_id)
    assert source is not None
    assert "authorized_actor_ids" not in (source.metadata_json or {})


def test_b7_creator_revocable_via_authorized_actor_ids(db_session: Session) -> None:
    """When authorized_actor_ids is set, creator access is only via the allow-list."""
    from semantic_memory.models.provenance import Source

    _ensure_writer(db_session, "owner")
    _ensure_writer(db_session, "delegate")
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(
        svc, external_id=f"revoke-{uuid.uuid4().hex[:8]}", actor_key="owner"
    )
    _e, stmt_id = _assert_managed(
        svc, source_id=source_id, value="owned", actor_key="owner"
    )
    owner = ActorService(db_session).require_active_actor("owner")
    delegate = ActorService(db_session).require_active_actor("delegate")

    # Owner sets allow-list to delegate only — creator privilege becomes revocable.
    transferred = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="owner",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            sources=[
                PlanEnsureSourceIntent(
                    client_item_id="src",
                    source_id=source_id,
                    metadata={"authorized_actor_ids": [str(delegate.id)]},
                )
            ],
        )
    )
    assert transferred.status == ExecutionPlanStatus.COMMITTED, transferred
    source = db_session.get(Source, source_id)
    assert source is not None
    assert source.created_by_actor_id == owner.id
    assert source.metadata_json["authorized_actor_ids"] == [str(delegate.id)]

    owner_denied = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="owner",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="owner-blocked",
                )
            ],
        )
    )
    assert owner_denied.status == ExecutionPlanStatus.BLOCKED
    assert any(
        b.error_code == "SOURCE_PERMISSION_DENIED" for b in owner_denied.blockers
    )

    delegate_ok = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="delegate",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="delegate-ok",
                )
            ],
        )
    )
    assert delegate_ok.status == ExecutionPlanStatus.COMMITTED, delegate_ok


def test_b7_independent_assertion_survives_managed_update(db_session: Session) -> None:
    """A updates exclusively managed X; independent Y on same subject (MANY) remains."""
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(svc, external_id=f"ind2-{uuid.uuid4().hex[:8]}")

    created = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="subj",
                    canonical_name=f"B7 Subj {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="ox",
                    canonical_name=f"B7 ObjX {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="oy",
                    canonical_name=f"B7 ObjY {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="ox2",
                    canonical_name=f"B7 ObjX2 {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                ),
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="x",
                    subject_client_item_id="subj",
                    predicate_key="relatedTo",
                    object_client_item_id="ox",
                    metadata=authority_metadata(managing_source_id=source_id),
                ),
                PlanStatementIntent(
                    client_item_id="y",
                    subject_client_item_id="subj",
                    predicate_key="relatedTo",
                    object_client_item_id="oy",
                ),
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    x_id = created.client_id_map["x"]
    y_id = created.client_id_map["y"]
    ox2 = created.client_id_map["ox2"]

    updated = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=x_id,
                    source_id=source_id,
                    object_entity_id=ox2,
                )
            ],
        )
    )
    assert updated.status == ExecutionPlanStatus.COMMITTED, updated
    y_row = db_session.get(Statement, y_id)
    assert y_row is not None
    assert y_row.status == StatementStatus.ASSERTED.value
    x_row = db_session.get(Statement, x_id)
    assert x_row is not None
    assert x_row.status == StatementStatus.SUPERSEDED.value


def test_b7_permission_revoked_between_prepare_and_commit(db_session: Session) -> None:
    from semantic_memory.models.provenance import Source
    from semantic_memory.services.actors import ActorService as AS

    _ensure_writer(db_session, "owner")
    _ensure_writer(db_session, "other")
    svc = MutationPlanService(db_session)
    source_id = _ensure_source(
        svc, external_id=f"prevoke-{uuid.uuid4().hex[:8]}", actor_key="owner"
    )
    _e, stmt_id = _assert_managed(
        svc, source_id=source_id, value="before", actor_key="owner"
    )

    prepared = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="owner",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="corr",
                    previous_statement_id=stmt_id,
                    source_id=source_id,
                    object_string="after",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY

    other = AS(db_session).require_active_actor("other")
    source = db_session.get(Source, source_id)
    assert source is not None
    source.created_by_actor_id = other.id
    db_session.flush()

    result = svc.commit(
        CommitPlanRequest(
            actor_key="owner",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert result.status == ExecutionPlanStatus.STALE
    row = db_session.get(Statement, stmt_id)
    assert row is not None and row.status == StatementStatus.ASSERTED.value
