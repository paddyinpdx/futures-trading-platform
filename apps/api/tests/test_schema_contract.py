"""
Schema Contract Tests using Schemathesis.

These tests validate that API responses conform to the OpenAPI schema.
They catch schema drift where the actual API returns different data
than what's documented in the response models.

Run with: pytest tests/test_schema_contract.py -v
Or standalone: schemathesis run http://localhost:8100/openapi.json
"""

import os

import pytest
from schemathesis import openapi

# Get API URL from environment or use test container default
# MUST match conftest.py - defaults to TEST container (port 8100), NOT production (8000)
API_URL = os.getenv("KERYX_API_URL", "http://localhost:8100")

# Load schema from the running API
schema = openapi.from_url(f"{API_URL}/openapi.json")


@pytest.fixture(scope="module")
def api_available():
    """Check if API is available before running contract tests."""
    import httpx

    try:
        response = httpx.get(f"{API_URL}/health", timeout=5)
        if response.status_code != 200:
            pytest.skip(f"API not healthy: {response.status_code}")
    except httpx.ConnectError:
        pytest.skip(f"API not available at {API_URL}")


class TestSchemaConformance:
    """
    Test that all API responses conform to their documented schemas.

    Schemathesis generates test cases from the OpenAPI spec and validates
    that responses match the expected structure.
    """

    @schema.parametrize()
    def test_api_responses_match_schema(self, api_available, case):
        """
        For each endpoint in the OpenAPI schema, verify responses conform.

        This test:
        1. Generates valid request parameters from the schema
        2. Calls the endpoint
        3. Validates the response matches the documented schema
        """
        # Skip endpoints that require authentication or special setup
        skip_paths = [
            "/webhook/alert",  # Requires valid TradingView payload
            "/simulation/",  # Stateful endpoints
            "/trades/manual",  # Creates data
            "/trades/close",  # Modifies data
            "/reports/eod",  # Triggers EOD processing
            "/alerts/manual",  # Plain-text branch fires TTS / Polly per call
        ]

        if any(skip in case.path for skip in skip_paths):
            pytest.skip(f"Skipping {case.path} - requires special setup")

        # Make the request
        response = case.call()

        # Validate response conforms to schema
        case.validate_response(response)


# CLI hook for running schemathesis directly
if __name__ == "__main__":
    import subprocess
    import sys

    # Run schemathesis with all checks enabled
    result = subprocess.run(
        [
            "schemathesis",
            "run",
            f"{API_URL}/openapi.json",
            "--checks",
            "all",
            "--max-examples=50",
        ],
        capture_output=False,
    )
    sys.exit(result.returncode)
