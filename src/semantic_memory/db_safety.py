"""Fail-closed database URL guards for non-production processes.

Automated tests and local tooling must be technically incapable of pointing at
the live AtlasSynapse knowledge database, even if DATABASE_URL is mis-set.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urlparse

# Production knowledge graph (Satellite Timescale deployment).
FORBIDDEN_DB_NAMES = frozenset(
    {
        "atlas_synapse",
        "atlas_synapse_backup_inspect",
    }
)
FORBIDDEN_HOST_MARKERS = frozenset(
    {
        "satellite-postgres-timescale",
    }
)
# Host-published production Postgres port on the Satellite host.
FORBIDDEN_HOST_PORTS = frozenset({2040})
FORBIDDEN_USERNAMES = frozenset(
    {
        "atlas_synapse_app",
        "satellite_admin",
    }
)

# Only these database names may be used by automated tests.
ALLOWED_TEST_DB_NAMES = frozenset(
    {
        "semantic_memory_test",
    }
)


@dataclass(frozen=True)
class ParsedDatabaseUrl:
    scheme: str
    host: str | None
    port: int | None
    database: str
    username: str | None


class DatabaseSafetyError(RuntimeError):
    """Raised when a process would use a forbidden database target."""


def parse_database_url(url: str) -> ParsedDatabaseUrl:
    normalized = url.replace("postgresql+psycopg://", "postgresql://", 1)
    normalized = normalized.replace("postgresql+psycopg2://", "postgresql://", 1)
    parsed = urlparse(normalized)
    database = unquote((parsed.path or "/").lstrip("/").split("?")[0] or "")
    return ParsedDatabaseUrl(
        scheme=parsed.scheme or "",
        host=(parsed.hostname or None),
        port=parsed.port,
        database=database,
        username=unquote(parsed.username) if parsed.username else None,
    )


def assert_not_production_database(url: str, *, context: str = "database access") -> None:
    """Reject known production knowledge-graph targets."""
    parsed = parse_database_url(url)
    reasons: list[str] = []
    if parsed.database in FORBIDDEN_DB_NAMES:
        reasons.append(f"database name '{parsed.database}' is production-reserved")
    host = (parsed.host or "").lower()
    for marker in FORBIDDEN_HOST_MARKERS:
        if marker in host:
            reasons.append(f"host '{parsed.host}' matches production marker '{marker}'")
    if parsed.port in FORBIDDEN_HOST_PORTS:
        reasons.append(f"port {parsed.port} is the Satellite production Postgres publish port")
    if parsed.username in FORBIDDEN_USERNAMES:
        reasons.append(f"username '{parsed.username}' is a production database role")
    if reasons:
        raise DatabaseSafetyError(
            f"Refusing {context}: " + "; ".join(reasons)
        )


def assert_test_database_url(url: str) -> None:
    """Fail closed unless URL targets an allowlisted automated-test database."""
    assert_not_production_database(url, context="test database access")
    parsed = parse_database_url(url)
    if parsed.database not in ALLOWED_TEST_DB_NAMES:
        raise DatabaseSafetyError(
            "Refusing test database access: database name "
            f"'{parsed.database}' is not in ALLOWED_TEST_DB_NAMES="
            f"{sorted(ALLOWED_TEST_DB_NAMES)}"
        )
    if not parsed.scheme.startswith("postgresql"):
        raise DatabaseSafetyError(
            f"Refusing test database access: unsupported scheme '{parsed.scheme}'"
        )
