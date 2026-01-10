"""
Schema Contract Tests using Schemathesis.

These tests validate that API responses conform to the OpenAPI schema.
They catch schema drift where the actual API returns different data
than what's documented in the response models.

Run with: pytest tests/test_schema_contract.py -v
Or standalone: schemathesis run http://localhost:8000/openapi.json
"""

import os

import pytest
import schemathesis

# Get API URL from environment or use default
API_URL = os.getenv("TEST_API_URL", "http://localhost:8000")

# Load schema from the running API
schema = schemathesis.from_uri(f"{API_URL}/openapi.json")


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
        ]

        if any(skip in case.path for skip in skip_paths):
            pytest.skip(f"Skipping {case.path} - requires special setup")

        # Make the request
        response = case.call()

        # Validate response conforms to schema
        case.validate_response(response)


class TestCriticalEndpoints:
    """
    Explicit tests for critical endpoints that must always conform.

    These are high-traffic endpoints where schema drift would be most impactful.
    """

    @schema.parametrize(endpoint="/health")
    def test_health_endpoint(self, api_available, case):
        """Health endpoint must always conform."""
        response = case.call()
        case.validate_response(response)

    @schema.parametrize(endpoint="/trades")
    def test_trades_endpoint(self, api_available, case):
        """Trades endpoint must always conform."""
        response = case.call()
        case.validate_response(response)

    @schema.parametrize(endpoint="/positions/open")
    def test_positions_endpoint(self, api_available, case):
        """Positions endpoint must always conform."""
        response = case.call()
        case.validate_response(response)

    @schema.parametrize(endpoint="/alerts")
    def test_alerts_endpoint(self, api_available, case):
        """Alerts endpoint must always conform."""
        response = case.call()
        case.validate_response(response)

    @schema.parametrize(endpoint="/levels/current")
    def test_levels_endpoint(self, api_available, case):
        """Levels endpoint must always conform."""
        response = case.call()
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
