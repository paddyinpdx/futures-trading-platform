"""
Webhook test configuration.

These tests require the test stack to be running:
    docker-compose -f docker-compose.test.yml up -d

Tests hit the webhook-test container on port 8102.
"""

import os

import httpx
import pytest

# Test webhook URL (port 8102 in test mode)
WEBHOOK_URL = os.environ.get("WEBHOOK_TEST_URL", "http://localhost:8102")


def pytest_configure(config):
    """Verify test container is accessible before running tests."""
    try:
        response = httpx.get(f"{WEBHOOK_URL}/health", timeout=5.0)
        if response.status_code != 200:
            pytest.exit(
                f"Webhook test container not healthy (status {response.status_code}). "
                "Start with: docker-compose -f docker-compose.test.yml up -d"
            )
    except httpx.ConnectError:
        pytest.exit(
            f"Cannot connect to webhook test container at {WEBHOOK_URL}. "
            "Start with: docker-compose -f docker-compose.test.yml up -d"
        )


@pytest.fixture
def webhook_url():
    """Return the webhook test URL."""
    return WEBHOOK_URL
