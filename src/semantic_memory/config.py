"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from semantic_memory.models.capabilities import DEFAULT_AGENT_CAPABILITIES


class Settings(BaseSettings):
    """Runtime settings for AtlasSynapse."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = Field(default="AtlasSynapse", alias="APP_NAME")
    app_env: str = Field(default="development", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    database_url: str = Field(
        default=(
            "postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/semantic_memory"
        ),
        alias="DATABASE_URL",
    )
    database_pool_size: int = Field(default=5, alias="DATABASE_POOL_SIZE", ge=1)
    database_max_overflow: int = Field(default=10, alias="DATABASE_MAX_OVERFLOW", ge=0)
    raw_payload_retention: Literal["none", "redacted", "full"] = Field(
        default="redacted",
        alias="RAW_PAYLOAD_RETENTION",
    )
    semantic_review_mode: Literal["disabled", "mock", "shadow", "external"] = Field(
        default="disabled",
        alias="SEMANTIC_REVIEW_MODE",
    )
    semantic_review_provider: str = Field(default="openai", alias="SEMANTIC_REVIEW_PROVIDER")
    semantic_review_model: str = Field(default="gpt-5.6-terra", alias="SEMANTIC_REVIEW_MODEL")
    semantic_review_model_version: str | None = Field(
        default=None, alias="SEMANTIC_REVIEW_MODEL_VERSION"
    )
    semantic_review_api_key: str = Field(default="", alias="SEMANTIC_REVIEW_API_KEY")
    semantic_review_api_base: str = Field(
        default="https://api.openai.com/v1",
        alias="SEMANTIC_REVIEW_API_BASE",
    )
    semantic_review_reasoning_effort: Literal["low", "medium", "high"] = Field(
        default="low",
        alias="SEMANTIC_REVIEW_REASONING_EFFORT",
    )
    semantic_review_max_candidates: int = Field(
        default=8, alias="SEMANTIC_REVIEW_MAX_CANDIDATES", ge=1, le=50
    )
    semantic_review_max_context_tokens: int = Field(
        default=2000, alias="SEMANTIC_REVIEW_MAX_CONTEXT_TOKENS", ge=200, le=32000
    )
    semantic_review_max_output_tokens: int = Field(
        default=500, alias="SEMANTIC_REVIEW_MAX_OUTPUT_TOKENS", ge=64, le=4000
    )
    semantic_review_approve_threshold: float = Field(
        default=0.85, alias="SEMANTIC_REVIEW_APPROVE_THRESHOLD", ge=0.0, le=1.0
    )
    semantic_review_reject_threshold: float = Field(
        default=0.85, alias="SEMANTIC_REVIEW_REJECT_THRESHOLD", ge=0.0, le=1.0
    )
    semantic_review_input_rate_per_token: str = Field(
        default="0.000002",
        alias="SEMANTIC_REVIEW_INPUT_RATE_PER_TOKEN",
    )
    semantic_review_output_rate_per_token: str = Field(
        default="0.000012",
        alias="SEMANTIC_REVIEW_OUTPUT_RATE_PER_TOKEN",
    )
    semantic_review_currency: str = Field(default="USD", alias="SEMANTIC_REVIEW_CURRENCY")
    semantic_review_timeout_seconds: float = Field(
        default=45.0, alias="SEMANTIC_REVIEW_TIMEOUT_SECONDS", gt=0
    )
    semantic_review_transient_retries: int = Field(
        default=2,
        alias="SEMANTIC_REVIEW_TRANSIENT_RETRIES",
        ge=0,
        le=5,
        description=(
            "Extra attempts after the first call for transient network/5xx failures only. "
            "Semantic rejections and invalid structured output are never retried."
        ),
    )
    semantic_review_retry_backoff_seconds: float = Field(
        default=0.5,
        alias="SEMANTIC_REVIEW_RETRY_BACKOFF_SECONDS",
        ge=0.0,
        le=10.0,
    )
    identity_review_mode: Literal["disabled", "mock", "shadow", "external"] = Field(
        default="disabled",
        alias="IDENTITY_REVIEW_MODE",
    )
    identity_review_provider: str = Field(default="openai", alias="IDENTITY_REVIEW_PROVIDER")
    identity_review_model: str = Field(
        default="gpt-5.6-terra",
        alias="IDENTITY_REVIEW_MODEL",
    )
    identity_review_api_key: str = Field(default="", alias="IDENTITY_REVIEW_API_KEY")
    identity_review_api_base: str = Field(
        default="",
        alias="IDENTITY_REVIEW_API_BASE",
    )
    identity_review_reasoning_effort: Literal["low", "medium", "high"] = Field(
        default="low",
        alias="IDENTITY_REVIEW_REASONING_EFFORT",
    )
    identity_review_max_candidates: int = Field(
        default=4, alias="IDENTITY_REVIEW_MAX_CANDIDATES", ge=1, le=8
    )
    identity_review_max_evidence_per_candidate: int = Field(
        default=8, alias="IDENTITY_REVIEW_MAX_EVIDENCE_PER_CANDIDATE", ge=1, le=20
    )
    identity_review_max_output_tokens: int = Field(
        default=400, alias="IDENTITY_REVIEW_MAX_OUTPUT_TOKENS", ge=64, le=2000
    )
    identity_review_timeout_seconds: float = Field(
        default=30.0, alias="IDENTITY_REVIEW_TIMEOUT_SECONDS", gt=0
    )
    write_clarification_ttl_minutes: int = Field(
        default=30, alias="WRITE_CLARIFICATION_TTL_MINUTES", ge=1, le=24 * 60
    )
    write_clarification_gc_days: int = Field(
        default=7, alias="WRITE_CLARIFICATION_GC_DAYS", ge=1, le=90
    )
    embedding_mode: Literal["disabled", "mock"] = Field(
        default="disabled",
        alias="EMBEDDING_MODE",
    )
    knowledge_extraction_mode: Literal["deterministic", "external"] = Field(
        default="deterministic",
        alias="KNOWLEDGE_EXTRACTION_MODE",
        description=(
            "deterministic: structure-aware local classifier (CI default). "
            "external: bounded OpenAI structured classifier for ambiguous fragments, "
            "falling back to deterministic rules."
        ),
    )
    knowledge_extraction_provider: str = Field(
        default="openai", alias="KNOWLEDGE_EXTRACTION_PROVIDER"
    )
    knowledge_extraction_model: str = Field(
        default="gpt-5.6-terra", alias="KNOWLEDGE_EXTRACTION_MODEL"
    )
    knowledge_extraction_api_key: str = Field(default="", alias="KNOWLEDGE_EXTRACTION_API_KEY")
    knowledge_extraction_api_base: str = Field(
        default="",
        alias="KNOWLEDGE_EXTRACTION_API_BASE",
    )
    knowledge_extraction_max_output_tokens: int = Field(
        default=800, alias="KNOWLEDGE_EXTRACTION_MAX_OUTPUT_TOKENS", ge=64, le=4000
    )
    knowledge_extraction_timeout_seconds: float = Field(
        default=45.0, alias="KNOWLEDGE_EXTRACTION_TIMEOUT_SECONDS", gt=0
    )
    mcp_transport: Literal["stdio", "http"] = Field(default="stdio", alias="MCP_TRANSPORT")
    mcp_max_inflight: int = Field(
        default=8,
        alias="MCP_MAX_INFLIGHT",
        ge=1,
        le=64,
        description=(
            "Max concurrent MCP tools/call handlers. Stdout writes remain serialized. "
            "Set to 1 to force single-flight dispatch (legacy behavior)."
        ),
    )
    mcp_tool_surface: Literal["agent", "advanced", "admin", "all", "option_b"] = Field(
        default="agent",
        alias="MCP_TOOL_SURFACE",
        description=(
            "Which MCP tools/list catalog to advertise. agent=compatibility default "
            "(legacy writes + stage/commit); option_b=clean-break prepare/commit "
            "surface; advanced=agent+investigation primitives; admin/all=full registry. "
            "Visibility is UX only — capability gates still enforce authorization. "
            "Production default remains agent until an authorized cutover."
        ),
    )
    mcp_actor_key: str = Field(
        default="chatgpt",
        alias="MCP_ACTOR_KEY",
        min_length=1,
        description=(
            "Server-owned actor key injected into all MCP mutation envelopes. "
            "MCP clients must not guess or supply actor_key."
        ),
    )
    mcp_response_budget_bytes: int = Field(
        default=8 * 1024 * 1024,
        alias="MCP_RESPONSE_BUDGET_BYTES",
        ge=64 * 1024,
        le=10 * 1024 * 1024,
        description=(
            "Max estimated MCP wire size (JSON × dual content/structuredContent) "
            "for assert_batch responses. Below the OpenAI tunnel 10MiB hard limit. "
            "Oversized full→compact→bounded; never flips a succeeded commit to failed."
        ),
    )
    http_host: str = Field(default="0.0.0.0", alias="HTTP_HOST")
    http_port: int = Field(default=8000, alias="HTTP_PORT", ge=1, le=65535)
    http_api_token: str = Field(default="", alias="HTTP_API_TOKEN")
    http_write_surface: Literal["legacy", "option_b"] = Field(
        default="legacy",
        alias="HTTP_WRITE_SURFACE",
        description=(
            "legacy keeps HTTP governed write routes (production default). "
            "option_b rejects those routes so governed mutations must use "
            "POST /v1/execution-plans/prepare, /commit, and /discard. Learning and TimeEvent "
            "HTTP writes stay available because they already use prepare/commit."
        ),
    )
    require_non_production_database: bool = Field(
        default=False,
        alias="REQUIRE_NON_PRODUCTION_DATABASE",
        description=(
            "When true, refuse production knowledge-graph DATABASE_URL targets. "
            "Used by isolated canary processes."
        ),
    )
    admin_api_token: str = Field(default="", alias="ADMIN_API_TOKEN")
    default_actor_capabilities: list[str] = Field(
        default_factory=lambda: [cap.value for cap in DEFAULT_AGENT_CAPABILITIES],
        alias="DEFAULT_ACTOR_CAPABILITIES",
    )
    usage_tracking_enabled: bool = Field(
        default=True,
        alias="USAGE_TRACKING_ENABLED",
        description=(
            "Record lightweight consumer request telemetry at the HTTP/MCP boundary. "
            "Failures never block knowledge operations."
        ),
    )
    usage_raw_retention_days: int = Field(
        default=30,
        alias="USAGE_RAW_RETENTION_DAYS",
        ge=1,
        le=3650,
        description="Days to retain raw consumer_request_event rows. Daily aggregates are kept.",
    )
    usage_maintenance_enabled: bool = Field(
        default=True,
        alias="USAGE_MAINTENANCE_ENABLED",
        description=(
            "Run scheduled usage aggregation and raw retention in the API process. "
            "Aggregation rebuilds daily totals before expired raw events are deleted."
        ),
    )
    usage_maintenance_interval_seconds: int = Field(
        default=3600,
        alias="USAGE_MAINTENANCE_INTERVAL_SECONDS",
        ge=30,
        le=86400,
        description="Interval for scheduled usage aggregation and raw retention.",
    )
    statistics_grant_actor_keys: list[str] = Field(
        default_factory=lambda: ["chatgpt"],
        alias="STATISTICS_GRANT_ACTOR_KEYS",
        description=(
            "Actor keys that receive the dedicated statistics capabilities. "
            "Existing actors are granted explicitly; knowledge.read is not expanded."
        ),
    )
    mutation_worker_enabled: bool = Field(default=True, alias="MUTATION_WORKER_ENABLED")
    mutation_worker_lease_seconds: int = Field(
        default=60, alias="MUTATION_WORKER_LEASE_SECONDS", ge=5, le=3600
    )
    mutation_worker_max_attempts: int = Field(
        default=5, alias="MUTATION_WORKER_MAX_ATTEMPTS", ge=1, le=50
    )
    mutation_queue_max_accepted: int = Field(
        default=100,
        alias="MUTATION_QUEUE_MAX_ACCEPTED",
        ge=1,
        le=100000,
        description="Backpressure: reject new async accepts above this queued depth.",
    )
    mutation_default_notification_recipient_key: str | None = Field(
        default=None,
        alias="MUTATION_DEFAULT_NOTIFICATION_RECIPIENT_KEY",
        description=(
            "Optional actor key used as notification recipient when the submitter "
            "does not set recipient_actor_key (personal inbox principal)."
        ),
    )
    notification_inbox_delegate_keys: list[str] = Field(
        default_factory=list,
        alias="NOTIFICATION_INBOX_DELEGATE_KEYS",
        description=(
            "Actor keys allowed to read another actor's notification inbox "
            "(e.g. Trim reading the owner principal). Empty = only self."
        ),
    )
    learning_delegate_actor_keys: list[str] = Field(
        default_factory=list,
        alias="LEARNING_DELEGATE_ACTOR_KEYS",
        description=(
            "Actor keys allowed to read/write learner-scoped Learning resources "
            "for any learner (e.g. ChatGPT as primary learning agent). Empty = "
            "only learner:{entity_id} or admin. Does not grant admin."
        ),
    )
    mutation_worker_poll_seconds: float = Field(
        default=2.0, alias="MUTATION_WORKER_POLL_SECONDS", ge=0.2, le=60.0
    )
    mutation_worker_batch_size: int = Field(
        default=1, alias="MUTATION_WORKER_BATCH_SIZE", ge=1, le=50
    )
    assert_batch_via_prepare_commit: bool = Field(
        default=True,
        alias="ASSERT_BATCH_VIA_PREPARE_COMMIT",
        description=(
            "When true, constructable assert_batch payloads use the universal "
            "prepare/commit engine (sync auto-commit). Dry-run prepares a READY "
            "plan and returns the inspectable preview without committing."
        ),
    )

    def validate_runtime_guards(self) -> None:
        """Apply production secret checks and optional non-production DB refusal."""
        if self.require_non_production_database:
            from semantic_memory.db_safety import assert_not_production_database

            assert_not_production_database(
                self.database_url, context="isolated canary process"
            )
        self.validate_production_secrets()

    def validate_production_secrets(self) -> None:
        """Fail closed when production is missing required shared secrets."""
        if self.app_env != "production":
            return
        missing: list[str] = []
        if not self.http_api_token:
            missing.append("HTTP_API_TOKEN")
        if not self.admin_api_token:
            missing.append("ADMIN_API_TOKEN")
        if "semantic_memory:semantic_memory@" in self.database_url:
            missing.append("DATABASE_URL (development default credentials)")
        if missing:
            raise ValueError("Production configuration is incomplete: " + ", ".join(missing))

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        if not value.startswith("postgresql"):
            raise ValueError("DATABASE_URL must be a PostgreSQL SQLAlchemy URL")
        return value

    @field_validator("default_actor_capabilities")
    @classmethod
    def validate_default_capabilities(cls, value: list[str]) -> list[str]:
        if "admin" in value:
            raise ValueError("DEFAULT_ACTOR_CAPABILITIES must not include admin")
        return value

    @property
    def sqlalchemy_database_uri(self) -> str:
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
