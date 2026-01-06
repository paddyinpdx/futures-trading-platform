#!/bin/bash
# Run API tests before commit using isolated test stack
# Tests run against a separate test database - production is never touched

set -e

TEST_API_URL="http://localhost:8100"
TEST_DB_PORT="5441"
TESTS_DIR="apps/api/tests/api"
COMPOSE_FILE="docker-compose.test.yml"

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

cleanup() {
    echo ""
    echo "Cleaning up test containers..."
    docker-compose -f "$COMPOSE_FILE" down -v --remove-orphans 2>/dev/null || true
}

# Set trap to cleanup on exit (success or failure)
trap cleanup EXIT

# Regenerate test schema from production schema (strip psql-specific commands)
echo "Regenerating test schema..."
grep -v '\\restrict' db/schema.sql | grep -v '\\unrestrict' > db/test-init.sql

echo "Starting isolated test stack..."
docker-compose -f "$COMPOSE_FILE" up -d --build --quiet-pull 2>/dev/null

# Wait for test API to be healthy
echo "Waiting for test API to be ready..."
MAX_ATTEMPTS=30
ATTEMPT=0
while [ $ATTEMPT -lt $MAX_ATTEMPTS ]; do
    if curl -s --max-time 2 "$TEST_API_URL/health" > /dev/null 2>&1; then
        echo -e "${GREEN}Test API is ready.${NC}"
        break
    fi
    ATTEMPT=$((ATTEMPT + 1))
    if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
        echo -e "${RED}ERROR: Test API failed to start after ${MAX_ATTEMPTS} attempts.${NC}"
        echo "Check logs with: docker-compose -f $COMPOSE_FILE logs api-test"
        exit 1
    fi
    sleep 1
done

# Get current log line count before tests
LOG_START_LINE=$(docker logs keryx-api-test 2>&1 | wc -l | tr -d ' ')

echo ""
echo "Running API tests against isolated test stack..."
cd apps/api

# Run unit tests first (fast, uses mocks/testcontainers)
echo "Running unit tests..."
python3 -m pytest tests/unit -q --tb=short

UNIT_EXIT_CODE=$?
if [ $UNIT_EXIT_CODE -ne 0 ]; then
    echo ""
    echo -e "${RED}ERROR: Unit tests failed. Fix the issues before committing.${NC}"
    exit 1
fi
echo -e "${GREEN}Unit tests passed.${NC}"
echo ""

# Run API tests with test stack environment variables
echo "Running API tests..."
KERYX_API_URL="$TEST_API_URL" \
KERYX_DB_HOST="localhost" \
KERYX_DB_PORT="$TEST_DB_PORT" \
KERYX_DB_NAME="keryx_test" \
KERYX_DB_USER="keryx" \
KERYX_DB_PASSWORD="keryx_test" \
python3 -m pytest tests/api -q --tb=short

TEST_EXIT_CODE=$?

if [ $TEST_EXIT_CODE -ne 0 ]; then
    echo ""
    echo -e "${RED}ERROR: Tests failed. Fix the issues before committing.${NC}"
    exit 1
fi

echo -e "${GREEN}All tests passed.${NC}"

# Check API logs for 500 errors during test run
echo ""
echo "Checking test API logs for 500 errors..."

ERRORS=$(docker logs keryx-api-test 2>&1 | tail -n +$((LOG_START_LINE + 1)) | grep -E "Internal Server Error|\[500\]|status.code.*500|response.*500" | grep -v "returning 200 anyway" || true)

if [ -n "$ERRORS" ]; then
    echo ""
    echo -e "${RED}ERROR: Test API logged 500 errors during test run:${NC}"
    echo "$ERRORS"
    echo ""
    echo "Tests passed but API had unhandled errors. Fix these before committing."
    exit 1
fi

echo -e "${GREEN}No 500 errors in test API logs.${NC}"
echo ""
echo -e "${GREEN}Pre-commit checks passed.${NC}"
