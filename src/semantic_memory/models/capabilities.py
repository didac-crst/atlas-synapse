"""Actor capability constants."""

from enum import StrEnum


class Capability(StrEnum):
    KNOWLEDGE_READ = "knowledge.read"
    KNOWLEDGE_WRITE = "knowledge.write"
    ONTOLOGY_READ = "ontology.read"
    ONTOLOGY_PROPOSE = "ontology.propose"
    ONTOLOGY_APPLY = "ontology.apply"
    FEEDBACK_CREATE = "feedback.create"
    FEEDBACK_READ = "feedback.read"
    FEEDBACK_MANAGE = "feedback.manage"
    STATISTICS_KNOWLEDGE_READ = "statistics.knowledge.read"
    STATISTICS_USAGE_READ = "statistics.usage.read"
    STATISTICS_OPERATIONS_READ = "statistics.operations.read"
    ADMIN = "admin"


DEFAULT_AGENT_CAPABILITIES: tuple[Capability, ...] = (
    Capability.KNOWLEDGE_READ,
    Capability.KNOWLEDGE_WRITE,
    Capability.ONTOLOGY_READ,
    Capability.ONTOLOGY_PROPOSE,
    Capability.ONTOLOGY_APPLY,
    Capability.FEEDBACK_CREATE,
)

STATISTICS_READER_CAPABILITIES: tuple[Capability, ...] = (
    Capability.STATISTICS_KNOWLEDGE_READ,
    Capability.STATISTICS_USAGE_READ,
    Capability.STATISTICS_OPERATIONS_READ,
)

DOMAIN_STATISTICS_CAPABILITY: dict[str, Capability] = {
    "knowledge": Capability.STATISTICS_KNOWLEDGE_READ,
    "usage": Capability.STATISTICS_USAGE_READ,
    "operational": Capability.STATISTICS_OPERATIONS_READ,
}
