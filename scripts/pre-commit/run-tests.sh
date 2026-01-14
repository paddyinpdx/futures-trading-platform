#!/bin/bash
# Run API tests using isolated test stack
# Tests run against a separate test database - production is never touched
#
# Usage:
#   ./run-tests.sh              # Default: quiet output for CI/pre-commit
#   ./run-tests.sh --verbose    # Verbose output with HTML report for interactive use
#   ./run-tests.sh --verbose -k zones  # Verbose + filter to specific tests
#   ./run-tests.sh -- -k zones  # Quiet mode with filter

set -e

TEST_API_URL="http://localhost:8100"
TEST_DB_PORT="5441"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
COMPOSE_FILE="$PROJECT_ROOT/docker-compose.test.yml"

# Color codes for output (using printf-compatible format)
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Parse arguments
VERBOSE=false
PYTEST_ARGS=""

while [[ $# -gt 0 ]]; do
    case $1 in
        --verbose|-v)
            VERBOSE=true
            shift
            ;;
        --)
            shift
            PYTEST_ARGS="$*"
            break
            ;;
        *)
            PYTEST_ARGS="$PYTEST_ARGS $1"
            shift
            ;;
    esac
done

# Set pytest output options based on mode
if [ "$VERBOSE" = true ]; then
    PYTEST_OUTPUT="-v --tb=short"
    HTML_REPORT="--html=tests/report.html --self-contained-html"
else
    PYTEST_OUTPUT="-q --tb=short"
    HTML_REPORT=""
fi

cleanup() {
    echo ""
    echo "Cleaning up test containers..."
    docker-compose -f "$COMPOSE_FILE" down -v --remove-orphans 2>/dev/null || true
}

# Set trap to cleanup on exit (success or failure)
trap cleanup EXIT

printf "Starting isolated test stack...\n"
cd "$PROJECT_ROOT"
docker-compose -f "$COMPOSE_FILE" up -d --build --quiet-pull 2>/dev/null

# Wait for test API to be healthy
printf "Waiting for test API to be ready...\n"
MAX_ATTEMPTS=30
ATTEMPT=0
while [ $ATTEMPT -lt $MAX_ATTEMPTS ]; do
    if curl -s --max-time 2 "$TEST_API_URL/health" > /dev/null 2>&1; then
        printf "${GREEN}Test API is ready.${NC}\n"
        break
    fi
    ATTEMPT=$((ATTEMPT + 1))
    if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
        printf "${RED}ERROR: Test API failed to start after ${MAX_ATTEMPTS} attempts.${NC}\n"
        echo "Check logs with: docker-compose -f $COMPOSE_FILE logs api-test"
        exit 1
    fi
    sleep 1
done

# Get current log line count before tests
LOG_START_LINE=$(docker logs keryx-api-test 2>&1 | wc -l | tr -d ' ')

echo ""
cd "$PROJECT_ROOT/apps/api"

# Track results for summary
UNIT_PASSED=0
UNIT_SKIPPED=0
UNIT_FAILED=0
API_PASSED=0
API_SKIPPED=0
API_FAILED=0

# Run unit tests first (fast, uses mocks/testcontainers)
printf "Running unit tests...\n"
UNIT_OUTPUT=$(python3 -m pytest tests/unit $PYTEST_OUTPUT 2>&1) || true
echo "$UNIT_OUTPUT"

# Extract counts from pytest output
if echo "$UNIT_OUTPUT" | grep -q "passed"; then
    UNIT_PASSED=$(echo "$UNIT_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' || echo 0)
fi
if echo "$UNIT_OUTPUT" | grep -q "skipped"; then
    UNIT_SKIPPED=$(echo "$UNIT_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' || echo 0)
fi
if echo "$UNIT_OUTPUT" | grep -q "failed"; then
    UNIT_FAILED=$(echo "$UNIT_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' || echo 0)
fi

if [ "$UNIT_FAILED" != "0" ] && [ -n "$UNIT_FAILED" ]; then
    echo ""
    printf "${RED}ERROR: Unit tests failed. Fix the issues before committing.${NC}\n"
    exit 1
fi
printf "${GREEN}Unit tests passed.${NC}\n"
echo ""

# Run API tests with test stack environment variables
printf "Running API tests...\n"
API_OUTPUT=$(KERYX_API_URL="$TEST_API_URL" \
KERYX_DB_HOST="localhost" \
KERYX_DB_PORT="$TEST_DB_PORT" \
KERYX_DB_NAME="keryx_test" \
KERYX_DB_USER="keryx" \
KERYX_DB_PASSWORD="keryx_test" \
python3 -m pytest tests/api $PYTEST_OUTPUT $HTML_REPORT $PYTEST_ARGS 2>&1) || true
echo "$API_OUTPUT"

# Extract counts from pytest output
if echo "$API_OUTPUT" | grep -q "passed"; then
    API_PASSED=$(echo "$API_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' || echo 0)
fi
if echo "$API_OUTPUT" | grep -q "skipped"; then
    API_SKIPPED=$(echo "$API_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' || echo 0)
fi
if echo "$API_OUTPUT" | grep -q "failed"; then
    API_FAILED=$(echo "$API_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' || echo 0)
fi

if [ "$API_FAILED" != "0" ] && [ -n "$API_FAILED" ]; then
    echo ""
    printf "${RED}ERROR: API tests failed. Fix the issues before committing.${NC}\n"
    exit 1
fi

printf "${GREEN}All tests passed.${NC}\n"

# Check API logs for 500 errors during test run
echo ""
printf "Checking test API logs for 500 errors...\n"

ERRORS=$(docker logs keryx-api-test 2>&1 | tail -n +$((LOG_START_LINE + 1)) | grep -E "Internal Server Error|\[500\]|status.code.*500|response.*500" | grep -v "returning 200 anyway" || true)

if [ -n "$ERRORS" ]; then
    echo ""
    printf "${RED}ERROR: Test API logged 500 errors during test run:${NC}\n"
    echo "$ERRORS"
    echo ""
    echo "Tests passed but API had unhandled errors. Fix these before committing."
    exit 1
fi

printf "${GREEN}No 500 errors in test API logs.${NC}\n"

# Run frontend tests (while test backend is still running)
echo ""
printf "Running frontend tests...\n"
cd "$PROJECT_ROOT/apps/web"

FRONTEND_PASSED=0
FRONTEND_SKIPPED=0
FRONTEND_FAILED=0

FRONTEND_OUTPUT=$(npm run test 2>&1) || true
echo "$FRONTEND_OUTPUT"

# Extract counts from Vitest output
if echo "$FRONTEND_OUTPUT" | grep -qE "[0-9]+ passed"; then
    FRONTEND_PASSED=$(echo "$FRONTEND_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' | head -1 || echo 0)
fi
if echo "$FRONTEND_OUTPUT" | grep -qE "[0-9]+ skipped"; then
    FRONTEND_SKIPPED=$(echo "$FRONTEND_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' | head -1 || echo 0)
fi
if echo "$FRONTEND_OUTPUT" | grep -qE "FAIL|failed"; then
    FRONTEND_FAILED=$(echo "$FRONTEND_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' | head -1 || echo 0)
    # If we see FAIL but no count, check for test file failures
    if [ -z "$FRONTEND_FAILED" ] || [ "$FRONTEND_FAILED" = "0" ]; then
        FAIL_COUNT=$(echo "$FRONTEND_OUTPUT" | grep -c "FAIL " || echo 0)
        if [ "$FAIL_COUNT" -gt 0 ]; then
            FRONTEND_FAILED=$FAIL_COUNT
        fi
    fi
fi

if [ "$FRONTEND_FAILED" != "0" ] && [ -n "$FRONTEND_FAILED" ]; then
    echo ""
    printf "${RED}ERROR: Frontend tests failed. Fix the issues before committing.${NC}\n"
    exit 1
fi

printf "${GREEN}Frontend tests passed.${NC}\n"

cd "$PROJECT_ROOT/apps/api"

# Print summary
echo ""
echo "========================================"
printf "  ${GREEN}TEST RESULTS SUMMARY${NC}\n"
echo "========================================"
echo ""
printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Test Suite" "Passed" "Skipped" "Failed"
echo "|-----------------|---------|---------|--------|"
printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Unit Tests" "${UNIT_PASSED:-0}" "${UNIT_SKIPPED:-0}" "${UNIT_FAILED:-0}"
printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "API Tests" "${API_PASSED:-0}" "${API_SKIPPED:-0}" "${API_FAILED:-0}"
printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Frontend Tests" "${FRONTEND_PASSED:-0}" "${FRONTEND_SKIPPED:-0}" "${FRONTEND_FAILED:-0}"
echo ""

if [ "$VERBOSE" = true ]; then
    printf "HTML Report: ${GREEN}file://$(pwd)/tests/report.html${NC}\n"
    echo ""
fi

printf "${GREEN}All checks passed.${NC}\n"

# Explicit cleanup (trap may not fire in all execution contexts)
cleanup
