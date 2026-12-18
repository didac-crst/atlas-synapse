"""Fail-closed database URL safeguards."""

from __future__ import annotations

import pytest

from semantic_memory.db_safety import (
    ALLOWED_TEST_DB_NAMES,
    DatabaseSafetyError,
    assert_not_production_database,
    assert_test_database_url,
)


def test_allows_semantic_memory_test() -> None:
    assert_test_database_url(
        "postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/semantic_memory_test"
    )


def test_rejects_production_db_name() -> None:
    with pytest.raises(DatabaseSafetyError, match="production-reserved"):
        assert_test_database_url(
            "postgresql+psycopg://atlas_synapse_app:x@localhost:5432/atlas_synapse"
        )


def test_rejects_production_host_marker() -> None:
    with pytest.raises(DatabaseSafetyError, match="production marker"):
        assert_not_production_database(
            "postgresql+psycopg://u:p@satellite-postgres-timescale:5432/anything"
        )


def test_rejects_production_host_port() -> None:
    with pytest.raises(DatabaseSafetyError, match="production Postgres publish port"):
        assert_not_production_database(
            "postgresql+psycopg://u:p@127.0.0.1:2040/semantic_memory_test"
        )


def test_rejects_production_username() -> None:
    with pytest.raises(DatabaseSafetyError, match="production database role"):
        assert_not_production_database(
            "postgresql+psycopg://atlas_synapse_app:x@localhost:5432/semantic_memory_test"
        )


def test_rejects_non_allowlisted_test_db_name() -> None:
    with pytest.raises(DatabaseSafetyError, match="not in ALLOWED_TEST_DB_NAMES"):
        assert_test_database_url(
            "postgresql+psycopg://semantic_memory:semantic_memory@localhost:5432/semantic_memory"
        )


def test_allowlist_is_narrow() -> None:
    assert ALLOWED_TEST_DB_NAMES == frozenset({"semantic_memory_test"})
