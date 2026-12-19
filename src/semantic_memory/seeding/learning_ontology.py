"""Idempotent Learning-related ontology bootstrap (clone / test only).

Does not target production. Ensures Concept / Curriculum / LearningObjective /
Certification / Technology and related predicates exist via governed propose+apply.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.models import ActorStatus, ActorType, Cardinality, ValueKind
from semantic_memory.models.capabilities import Capability
from semantic_memory.repositories.actors import ActorRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.proposals import (
    ApplyProposalRequest,
    ProposeClassRequest,
    ProposePredicateRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.proposals import ProposalService

_PROPOSER = "learning-onto-proposer"
_APPLIER = "learning-onto-applier"

LEARNING_CLASSES: tuple[tuple[str, str, str], ...] = (
    ("Concept", "Concept", "Abstract knowledge unit (principle, pattern, idea)."),
    ("Curriculum", "Curriculum", "Reusable programme identity; not a tree node."),
    (
        "LearningObjective",
        "Learning Objective",
        "Assessable capability statement (be able to…).",
    ),
    ("Certification", "Certification", "Formal credential; distinct from Curriculum."),
    ("Technology", "Technology", "Named technology, platform, or cloud service."),
)

LEARNING_PREDICATES: tuple[tuple[str, str, list[str], list[str]], ...] = (
    (
        "coversKnowledge",
        "Curriculum or material covers a knowledge entity (semantic, not tree membership).",
        ["Curriculum", "Document"],
        ["Concept", "Skill", "LearningObjective", "Technology", "Thing"],
    ),
    (
        "requiresKnowledgeOf",
        "Universal semantic prerequisite (not curriculum tree edges).",
        ["Concept", "Skill", "LearningObjective", "Technology", "Thing"],
        ["Concept", "Skill", "LearningObjective", "Technology", "Thing"],
    ),
    (
        "addressesKnowledge",
        "LearningObjective addresses a knowledge entity.",
        ["LearningObjective"],
        ["Concept", "Skill", "Technology", "Thing"],
    ),
    (
        "preparesFor",
        "Curriculum prepares for a Certification.",
        ["Curriculum"],
        ["Certification"],
    ),
)


def _envelope(actor_key: str) -> dict[str, Any]:
    return {
        "actor_key": actor_key,
        "request_id": uuid.uuid4(),
        "idempotency_key": str(uuid.uuid4()),
    }


def ensure_learning_ontology_actors(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key=_PROPOSER, actor_type=ActorType.AGENT)
    )
    existing = ActorRepository(session).find_by_key(_APPLIER)
    if existing is None:
        ActorRepository(session).create(
            key=_APPLIER,
            actor_type=ActorType.SERVICE,
            status=ActorStatus.ACTIVE,
            capabilities=[
                Capability.ONTOLOGY_READ.value,
                Capability.ONTOLOGY_PROPOSE.value,
                Capability.ONTOLOGY_APPLY.value,
                Capability.KNOWLEDGE_READ.value,
                Capability.KNOWLEDGE_WRITE.value,
            ],
        )
    session.flush()


def ensure_learning_ontology(session: Session) -> dict[str, Any]:
    """Propose+apply missing Learning classes/predicates. Idempotent."""
    ensure_learning_ontology_actors(session)
    ontology = OntologyRepository(session)
    proposals = ProposalService(session)
    classes: list[dict[str, Any]] = []
    predicates: list[dict[str, Any]] = []

    for key, label, description in LEARNING_CLASSES:
        existing = ontology.get_class_by_key(namespace_key="core", class_key=key)
        if existing is not None and not existing.is_deprecated:
            classes.append({"key": key, "status": "already_exists", "class_id": str(existing.id)})
            continue
        proposed = proposals.propose_class(
            ProposeClassRequest(
                **_envelope(_PROPOSER),
                key=key,
                label=label,
                description=description,
                parent_keys=["Thing"],
                summary=f"Learning ontology bootstrap: add {key}",
            )
        )
        session.flush()
        applied = proposals.apply_proposal(
            ApplyProposalRequest(**_envelope(_APPLIER), proposal_id=proposed.proposal.id)
        )
        session.flush()
        classes.append(
            {
                "key": key,
                "status": "applied",
                "proposal_id": str(proposed.proposal.id),
                "apply_outcome": str(applied.outcome),
            }
        )

    for key, description, domains, ranges in LEARNING_PREDICATES:
        existing = ontology.get_predicate_by_key(namespace_key="core", predicate_key=key)
        if existing is not None and not existing.is_deprecated:
            predicates.append(
                {
                    "key": key,
                    "status": "already_exists",
                    "predicate_id": str(existing.id),
                }
            )
            continue
        def _present(class_key: str) -> bool:
            row = ontology.get_class_by_key(namespace_key="core", class_key=class_key)
            return row is not None and not row.is_deprecated

        domain_keys = [d for d in domains if _present(d)]
        range_keys = [r for r in ranges if _present(r)]
        if not domain_keys or not range_keys:
            predicates.append({"key": key, "status": "skipped_missing_endpoints"})
            continue
        proposed = proposals.propose_predicate(
            ProposePredicateRequest(
                **_envelope(_PROPOSER),
                key=key,
                label=key,
                description=description,
                value_kind=ValueKind.ENTITY,
                cardinality=Cardinality.MANY,
                domain_keys=domain_keys,
                range_keys=range_keys,
                summary=f"Learning ontology bootstrap: add {key}",
            )
        )
        session.flush()
        applied = proposals.apply_proposal(
            ApplyProposalRequest(**_envelope(_APPLIER), proposal_id=proposed.proposal.id)
        )
        session.flush()
        predicates.append(
            {
                "key": key,
                "status": "applied",
                "proposal_id": str(proposed.proposal.id),
                "apply_outcome": str(applied.outcome),
            }
        )

    return {"classes": classes, "predicates": predicates}
