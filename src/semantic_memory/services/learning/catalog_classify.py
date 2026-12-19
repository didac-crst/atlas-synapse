"""Intrinsic classification and knowledge-key derivation for Learning catalogs.

Source prompts are not 1:1 with ULKM entities. Assessment questions evaluate
competence; they are source material, not automatically Concepts or
LearningObjectives.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass


SOURCE_SYSTEM = "gcp-pca-catalog"

# Known technology / cloud-service lexicon → (canonical_name, class_key).
# Prefer Technology when the ontology class exists; callers may fall back.
TECHNOLOGY_LEXICON: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"\bkubernetes\b", re.I), "Kubernetes", "Technology"),
    (re.compile(r"\bgke\b", re.I), "Google Kubernetes Engine", "Technology"),
    (re.compile(r"\bcloud run\b", re.I), "Google Cloud Run", "Technology"),
    (re.compile(r"\bcompute engine\b", re.I), "Google Compute Engine", "Technology"),
    (re.compile(r"\bapp engine\b", re.I), "Google App Engine", "Technology"),
    (re.compile(r"\bcloud storage\b", re.I), "Google Cloud Storage", "Technology"),
    (re.compile(r"\bbigquery\b", re.I), "BigQuery", "Technology"),
    (re.compile(r"\bpubsub\b", re.I), "Cloud Pub/Sub", "Technology"),
    (re.compile(r"\bcloud sql\b", re.I), "Cloud SQL", "Technology"),
    (re.compile(r"\bcloud spanner\b", re.I), "Cloud Spanner", "Technology"),
    (re.compile(r"\biam\b", re.I), "Identity and Access Management", "Technology"),
    (re.compile(r"\bvpc\b", re.I), "Virtual Private Cloud", "Technology"),
    (re.compile(r"\bload balanc", re.I), "Cloud Load Balancing", "Technology"),
    (re.compile(r"\bterraform\b", re.I), "Terraform", "Technology"),
)

_OBJECTIVE_MARKERS = (
    "explain the",
    "explain how",
    "be able to",
    "differentiate",
    "compare and",
    "describe how",
    "identify how",
)
_QUESTION_STARTERS = (
    "how ",
    "what ",
    "which ",
    "when ",
    "why ",
    "you ",
    "an ",
    "a ",
    "the ",
    "during ",
    "enable ",
    "configure ",
    "create ",
    "list ",
    "delete ",
    "update ",
    "upload ",
    "download ",
    "make ",
    "ensure ",
    "divide ",
    "handles ",
    "decides ",
    "pods ",
    "node ",
    "my ",
)
_SKILL_STARTERS = (
    "design ",
    "implement ",
    "deploy ",
    "configure ",
    "architect ",
    "troubleshoot ",
    "migrate ",
)


@dataclass(frozen=True, slots=True)
class KnowledgeCandidate:
    """Canonical ULKM knowledge identity proposed during prepare."""

    knowledge_key: str
    canonical_name: str
    class_key: str
    external_id: str
    description: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class SourceRecordView:
    """One catalog source row — not a ULKM identity."""

    source_record_id: str
    chapter: str
    slide: str
    slide_title: str
    source_prompt: str
    rewritten_question: str
    row_index: int
    knowledge_key: str | None
    material_kind: str  # knowledge_label | assessment_question | scenario


def normalize_label(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def knowledge_external_id(knowledge_key: str) -> str:
    digest = hashlib.sha256(knowledge_key.encode("utf-8")).hexdigest()[:32]
    return f"knowledge:{digest}"


def source_record_id(*, catalog_id: str, chapter: str, slide: str, row_index: int) -> str:
    return f"{catalog_id}:row:{chapter}:{slide}:{row_index}"


def is_clean_knowledge_label(prompt: str) -> bool:
    """Short titled terms suitable as Concept/Technology names — not OCR vignettes."""
    prompt = normalize_label(prompt)
    if not prompt or "?" in prompt:
        return False
    low = prompt.lower()
    if any(low.startswith(s) for s in _QUESTION_STARTERS):
        return False
    if len(prompt.split()) > 8 or len(prompt) > 80:
        return False
    return True


def match_technology(text: str) -> tuple[str, str] | None:
    for pattern, canonical, class_key in TECHNOLOGY_LEXICON:
        if pattern.search(text or ""):
            return canonical, class_key
    return None


def _technology_candidate(canonical: str, class_key: str, *, reason: str) -> KnowledgeCandidate:
    key = f"tech:{canonical.casefold()}"
    return KnowledgeCandidate(
        knowledge_key=key,
        canonical_name=canonical,
        class_key=class_key,
        external_id=knowledge_external_id(key),
        description=None,
        reason=reason,
    )


def classify_knowledge_label(label: str) -> tuple[str, str, str]:
    """Return (canonical_name, class_key, reason) for a clean knowledge label."""
    label = normalize_label(label)
    tech = match_technology(label)
    if tech is not None and label.casefold() in {
        tech[0].casefold(),
        "kubernetes",
        "gke",
        "cloud run",
        "k8s",
        "google cloud run",
        "google kubernetes engine",
    }:
        return tech[0], tech[1], "technology_lexicon"

    low = label.lower()
    if any(m in low for m in _OBJECTIVE_MARKERS) or label.endswith("?"):
        return label, "LearningObjective", "objective_phrasing"
    if any(low.startswith(s) for s in _SKILL_STARTERS) and len(label.split()) <= 12:
        return label, "Skill", "practical_skill_phrasing"
    return label, "Concept", "abstract_or_titled_term"


def derive_knowledge_for_row(
    *,
    chapter: str,
    slide: str,
    slide_title: str,
    source_prompt: str,
) -> tuple[KnowledgeCandidate | None, str]:
    """Map a source row to at most one knowledge candidate + material_kind.

    Assessment vignettes do not become their own ULKM entities; they attach to
    the slide topic (or a matched technology) as evaluation material.
    """
    prompt = normalize_label(source_prompt)
    title = normalize_label(slide_title)

    if is_clean_knowledge_label(prompt):
        canonical, class_key, reason = classify_knowledge_label(prompt)
        if class_key == "Technology":
            return _technology_candidate(canonical, class_key, reason=reason), "knowledge_label"
        key = f"label:{canonical.casefold()}"
        return (
            KnowledgeCandidate(
                knowledge_key=key,
                canonical_name=canonical,
                class_key=class_key,
                external_id=knowledge_external_id(key),
                description=None,
                reason=reason,
            ),
            "knowledge_label",
        )

    # Prefer a technology named in the slide title when the prompt is a vignette.
    tech = match_technology(title) or match_technology(prompt)
    if tech is not None:
        canonical, class_key = tech
        return (
            _technology_candidate(canonical, class_key, reason="technology_from_context"),
            "assessment_question",
        )

    if title:
        key = (
            f"slide:{normalize_label(chapter).casefold()}|"
            f"{normalize_label(slide)}|{title.casefold()}"
        )
        # Qualify slide topics so near-name identity resolve does not collide
        # related titles in the same prepare/commit batch
        # (e.g. "Instance Group Scenarios" vs "... [1/2]").
        qualified = f"{title} ({chapter}, slide {slide})"
        return (
            KnowledgeCandidate(
                knowledge_key=key,
                canonical_name=qualified[:200],
                class_key="Concept",
                external_id=knowledge_external_id(key),
                description=f"Topic from {chapter} / slide {slide}",
                reason="slide_topic_for_assessment_material",
            ),
            "assessment_question",
        )

    return None, "assessment_question"


def catalog_content_hash(rows: list[dict[str, str]], *, catalog_id: str, version: str) -> str:
    """Deterministic hash of catalog identity + ordered row payloads."""
    parts = [f"catalog={catalog_id}", f"version={version}"]
    for idx, row in enumerate(rows):
        parts.append(
            "|".join(
                [
                    str(idx),
                    normalize_label(row.get("chapter", "")),
                    normalize_label(row.get("slide", "")),
                    normalize_label(row.get("slide_title", "")),
                    normalize_label(row.get("source_prompt", "")),
                    normalize_label(row.get("rewritten_question", "")),
                    normalize_label(row.get("good_answer", "")),
                ]
            )
        )
    blob = "\n".join(parts).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
