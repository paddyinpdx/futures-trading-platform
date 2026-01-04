"""
Integration Test Fixtures

Uses the same testcontainers setup from unit tests for consistency.
"""

from tests.unit.conftest import (
    postgres_container,
    db,
    db_with_sample_data,
)

# Re-export fixtures for integration tests
__all__ = [
    "postgres_container",
    "db",
    "db_with_sample_data",
]
