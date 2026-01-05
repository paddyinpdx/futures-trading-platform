"""
Integration Test Fixtures

Uses the same testcontainers setup from unit tests for consistency.
"""

from tests.unit.conftest import (
    db,
    db_with_sample_data,
    postgres_container,
)

# Re-export fixtures for integration tests
__all__ = [
    "postgres_container",
    "db",
    "db_with_sample_data",
]
