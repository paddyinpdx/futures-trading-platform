#!/bin/bash
# Run API tests before commit
# Requires the API container to be running

set -e

API_URL="http://localhost:8000/health"
TESTS_DIR="apps/api/tests/api"
API_CONTAINER="keryx-api"

# Check if API is running
if ! curl -s --max-time 2 "$API_URL" > /dev/null 2>&1; then
    echo "ERROR: API container is not running. Start it with: docker-compose up -d api"
    echo "Skipping tests - commit will proceed but tests were not run."
    echo ""
    echo "To enforce tests, ensure the API container is running before committing."
    exit 0  # Don't block commit, but warn
fi

# Get current log line count before tests
LOG_START_LINE=$(docker logs "$API_CONTAINER" 2>&1 | wc -l | tr -d ' ')

echo "Running API tests..."
cd apps/api

# Run tests with minimal output for speed
python3 -m pytest tests/api -q --tb=short
TEST_EXIT_CODE=$?

if [ $TEST_EXIT_CODE -ne 0 ]; then
    echo ""
    echo "ERROR: Tests failed. Fix the issues before committing."
    exit 1
fi

echo "All tests passed."

# Check API logs for 500 errors during test run
echo ""
echo "Checking API container logs for 500 errors..."

# Get logs from after test start and check for HTTP 500s
# Pattern matches: "500 Internal Server Error" or "[500]" log entries
# Excludes: "returning 200 anyway" (handled webhook errors) and "500%" (config values)
ERRORS=$(docker logs "$API_CONTAINER" 2>&1 | tail -n +$((LOG_START_LINE + 1)) | grep -E "Internal Server Error|\[500\]|status.code.*500|response.*500" | grep -v "returning 200 anyway" || true)

if [ -n "$ERRORS" ]; then
    echo ""
    echo "ERROR: API container logged 500 errors during test run:"
    echo "$ERRORS"
    echo ""
    echo "Tests passed but API had unhandled errors. Fix these before committing."
    exit 1
fi

echo "No 500 errors in API logs."
echo ""
echo "Pre-commit checks passed."
