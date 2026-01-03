"""
Integration Test Fixtures

Uses the same testcontainers setup from unit tests for consistency.
"""

import pytest
from tests.unit.conftest import (
    postgres_container,
    db,
    db_with_sample_data,
    init_database_sync,
    MINIMAL_SCHEMA,
)

# Re-export fixtures for integration tests
__all__ = [
    'postgres_container',
    'db',
    'db_with_sample_data',
]
