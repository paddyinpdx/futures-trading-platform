#!/bin/bash
# Run tests using isolated test stack
# Tests run against a separate test database - production is never touched
#
# Usage:
#   ./run-tests.sh              # Run all tests (default)
#   ./run-tests.sh --unit       # Run only unit tests (no docker needed)
#   ./run-tests.sh --integration  # Run only integration tests (no docker stack; testcontainers handles DB)
#   ./run-tests.sh --api        # Run only API tests (starts test stack)
#   ./run-tests.sh --webhook    # Run only webhook tests (starts test stack)
#   ./run-tests.sh --web        # Run only frontend tests (starts test stack)
#   ./run-tests.sh --verbose    # Verbose output with HTML reports
#   ./run-tests.sh --verbose -k zones  # Verbose + filter to specific tests

set -e

TEST_API_URL="http://localhost:8100"
TEST_DB_PORT="5441"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
COMPOSE_FILE="$PROJECT_ROOT/docker-compose.test.yml"
MARKER_FILE="$PROJECT_ROOT/.tests-passed"

# Activate project venv if it exists
if [ -f "$PROJECT_ROOT/venv-client/bin/activate" ]; then
    source "$PROJECT_ROOT/venv-client/bin/activate"
else
    echo ""
    echo "WARNING: Virtual environment not found at $PROJECT_ROOT/venv-client"
    echo "Create it with: python3 -m venv $PROJECT_ROOT/venv-client"
    echo "Then install dependencies: source $PROJECT_ROOT/venv-client/bin/activate && pip install -r $PROJECT_ROOT/apps/api/requirements.txt"
    echo ""
fi

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Auto-retry a pytest invocation once on a transient/infra flake.
#
# The test containers (docker-compose stack + Python testcontainers) can lose a
# cold-start race: the API /health returns 200 before the DB pool is warm, so
# the first run can fail with a non-zero exit but NO actual test failures. A
# second run against the now-warm stack passes. Without this, that flake forces
# a manual re-run of the whole suite and doubles wall-clock.
#
# A failure is treated as transient ONLY when the output has no counted test
# failures ("N failed" / "N error[s]"). Real test failures are returned
# immediately and never retried. The function always returns 0; callers read
# the result from RT_OUTPUT / RT_CODE (mirrors the existing set +e capture so
# `set -e` never trips on a non-zero suite).
run_pytest_with_retry() {
    local label="$1"
    shift
    local attempt
    for attempt in 1 2; do
        set +e
        RT_OUTPUT=$("$@" 2>&1)
        RT_CODE=$?
        set -e
        [ "$RT_CODE" -eq 0 ] && return 0
        if echo "$RT_OUTPUT" | grep -qE '[0-9]+ (failed|error)'; then
            return 0
        fi
        if [ "$attempt" -eq 1 ]; then
            printf "${YELLOW}%s: exit %s with no test failures — likely a cold-start container flake. Retrying once...${NC}\n" "$label" "$RT_CODE"
            sleep 3
        fi
    done
    return 0
}

# Parse arguments
VERBOSE=false
RUN_UNIT=false
RUN_INTEGRATION=false
RUN_API=false
RUN_WEBHOOK=false
RUN_WEB=false
RUN_ALL=true
PYTEST_ARGS=()

while [[ $# -gt 0 ]]; do
    case $1 in
        --verbose|-v)
            VERBOSE=true
            shift
            ;;
        --unit)
            RUN_UNIT=true
            RUN_ALL=false
            shift
            ;;
        --integration)
            RUN_INTEGRATION=true
            RUN_ALL=false
            shift
            ;;
        --api)
            RUN_API=true
            RUN_ALL=false
            shift
            ;;
        --webhook)
            RUN_WEBHOOK=true
            RUN_ALL=false
            shift
            ;;
        --web)
            RUN_WEB=true
            RUN_ALL=false
            shift
            ;;
        -k|-m)
            PYTEST_ARGS+=("$1" "$2")
            shift 2
            ;;
        --)
            shift
            PYTEST_ARGS+=("$@")
            break
            ;;
        *)
            PYTEST_ARGS+=("$1")
            shift
            ;;
    esac
done

# If --all or no specific test type, run everything
if [ "$RUN_ALL" = true ]; then
    RUN_UNIT=true
    RUN_INTEGRATION=true
    RUN_API=true
    RUN_WEBHOOK=true
    RUN_WEB=true
fi

# Set pytest output options based on mode
if [ "$VERBOSE" = true ]; then
    PYTEST_OUTPUT="-v --tb=short"
else
    PYTEST_OUTPUT="-q --tb=short"
fi

# Track results for summary
UNIT_PASSED=0
UNIT_SKIPPED=0
UNIT_FAILED=0
INTEGRATION_PASSED=0
INTEGRATION_SKIPPED=0
INTEGRATION_FAILED=0
API_PASSED=0
API_SKIPPED=0
API_FAILED=0
WEBHOOK_PASSED=0
WEBHOOK_SKIPPED=0
WEBHOOK_FAILED=0
FRONTEND_PASSED=0
FRONTEND_SKIPPED=0
FRONTEND_FAILED=0
STACK_STARTED=false

cleanup() {
    if [ "$STACK_STARTED" = true ]; then
        echo ""
        echo "Cleaning up test containers..."
        docker-compose -f "$COMPOSE_FILE" down -v --remove-orphans 2>/dev/null || true
        # Remove dangling images to prevent disk bloat from repeated builds
        docker image prune -f 2>/dev/null || true
        # Remove BuildKit cache — this is the main source of Docker disk bloat.
        # Each rebuild creates cached layers that accumulate to tens of GB.
        docker builder prune -f 2>/dev/null || true
    fi
}

# Check if Docker images need rebuilding (only when deps or Dockerfile change)
needs_rebuild() {
    local marker="$PROJECT_ROOT/.docker-build-hash"
    local current_hash
    current_hash=$(cat "$PROJECT_ROOT/apps/api/requirements.txt" "$PROJECT_ROOT/apps/api/Dockerfile" "$PROJECT_ROOT/apps/webhook/requirements.txt" "$PROJECT_ROOT/apps/webhook/Dockerfile" 2>/dev/null | shasum -a 256 | cut -d' ' -f1)

    if [ -f "$marker" ] && [ "$(cat "$marker")" = "$current_hash" ]; then
        # Check that images actually exist (not just that hash matches)
        if docker image inspect keryx-test-api-test >/dev/null 2>&1; then
            return 1  # No rebuild needed
        fi
    fi

    echo "$current_hash" > "$marker"
    return 0  # Rebuild needed
}

start_test_stack() {
    # Accept optional list of services to start (default: all)
    local services=("$@")

    printf "Starting isolated test stack...\n"
    cd "$PROJECT_ROOT"

    # Only rebuild images when dependencies or Dockerfiles change.
    # Code changes are picked up via volume mounts + hot reload.
    local build_flag=""
    if needs_rebuild; then
        build_flag="--build"
        printf "Dependencies changed — rebuilding images...\n"
    fi

    if [ ${#services[@]} -gt 0 ]; then
        docker-compose -f "$COMPOSE_FILE" up -d $build_flag --quiet-pull "${services[@]}"
    else
        docker-compose -f "$COMPOSE_FILE" up -d $build_flag --quiet-pull
    fi
    # Mark stack as started so cleanup runs even if health check fails
    STACK_STARTED=true
}

# Set trap to cleanup on exit (success or failure)
trap cleanup EXIT

# ============================================================================
# UNIT TESTS
# ============================================================================
if [ "$RUN_UNIT" = true ]; then
    echo ""
    printf "Running unit tests...\n"
    cd "$PROJECT_ROOT/apps/api"

    UNIT_HTML=""
    if [ "$VERBOSE" = true ]; then
        UNIT_HTML="--html=tests/report-unit.html --self-contained-html"
    fi

    run_pytest_with_retry "Unit tests" python3 -m pytest tests/unit $PYTEST_OUTPUT $UNIT_HTML "${PYTEST_ARGS[@]}"
    UNIT_OUTPUT="$RT_OUTPUT"
    UNIT_EXIT_CODE="$RT_CODE"
    echo "$UNIT_OUTPUT"

    # Extract counts from pytest output
    if echo "$UNIT_OUTPUT" | grep -q "passed"; then
        UNIT_PASSED=$(echo "$UNIT_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$UNIT_OUTPUT" | grep -q "skipped"; then
        UNIT_SKIPPED=$(echo "$UNIT_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$UNIT_OUTPUT" | grep -q "failed"; then
        UNIT_FAILED=$(echo "$UNIT_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi

    if [ "$UNIT_EXIT_CODE" -ne 0 ]; then
        echo ""
        printf "${RED}ERROR: Unit tests failed.${NC}\n"
        exit 1
    fi
    printf "${GREEN}Unit tests passed.${NC}\n"
fi

# ============================================================================
# INTEGRATION TESTS
# Run FakeIB-driven broker integration tests and DB-backed integration tests.
# These use Python testcontainers for Postgres (no docker-compose stack needed)
# and a process-local FakeIB substitute for ib_async.IB. Catches the bug
# category that pure unit tests miss: anything that requires the real
# IBKRClient → ib_async interface contract, exercised end-to-end.
# ============================================================================
if [ "$RUN_INTEGRATION" = true ]; then
    echo ""
    printf "Running integration tests...\n"
    cd "$PROJECT_ROOT/apps/api"

    # Run only the FakeIB-driven integration suites — these use Python
    # testcontainers for their DB needs and do NOT require the
    # docker-compose test stack (which is what --api covers). The
    # DB-backed files in tests/integration/ (test_cb_direction_change,
    # test_cross_family_direction_change, test_data_availability,
    # test_exit_settings_propagation, test_historical_prices) run under
    # --api via directory collection — see the --api block.
    #
    # Note: ``test_pending_trade_deletion_race.py`` ALSO drives FakeIB
    # but is deliberately omitted here — running two module-scoped
    # FakeIB harnesses in the same pytest session triggers an asyncpg
    # cross-loop binding error in ``main.py``'s pool globals. Run it
    # standalone (`run-tests.sh --api tests/integration/test_pending_trade_deletion_race.py`)
    # until the integration harness is extracted into a session-scoped
    # conftest fixture.
    run_pytest_with_retry "Integration tests" python3 -m pytest \
        tests/integration/test_fake_ib_smoke.py \
        tests/integration/test_fake_ib_ibkr_client.py \
        tests/integration/test_trade_mgmt_suite.py \
        $PYTEST_OUTPUT "${PYTEST_ARGS[@]}"
    INTEGRATION_OUTPUT="$RT_OUTPUT"
    INTEGRATION_EXIT_CODE="$RT_CODE"
    echo "$INTEGRATION_OUTPUT"

    if echo "$INTEGRATION_OUTPUT" | grep -q "passed"; then
        INTEGRATION_PASSED=$(echo "$INTEGRATION_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$INTEGRATION_OUTPUT" | grep -q "skipped"; then
        INTEGRATION_SKIPPED=$(echo "$INTEGRATION_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$INTEGRATION_OUTPUT" | grep -q "failed"; then
        INTEGRATION_FAILED=$(echo "$INTEGRATION_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi

    if [ "$INTEGRATION_EXIT_CODE" -ne 0 ]; then
        echo ""
        printf "${RED}ERROR: Integration tests failed.${NC}\n"
        exit 1
    fi
    printf "${GREEN}Integration tests passed.${NC}\n"
fi

# ============================================================================
# API TESTS
# ============================================================================
if [ "$RUN_API" = true ]; then
    start_test_stack postgres-test api-test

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
    printf "Running API tests...\n"
    cd "$PROJECT_ROOT/apps/api"

    API_HTML=""
    if [ "$VERBOSE" = true ]; then
        API_HTML="--html=tests/report-api.html --self-contained-html"
    fi

    # Collect tests/integration/ by directory so new DB-backed integration
    # tests run by default instead of being silently ignored. Only the FakeIB
    # harness suites are excluded here — they use process-local testcontainers
    # + a FakeIB substitute and run under --integration (some can't even share
    # a pytest session; see that block). Everything else in tests/integration/
    # is db_pool/testcontainer-backed and belongs with the --api stack.
    run_pytest_with_retry "API tests" env \
        KERYX_API_URL="$TEST_API_URL" \
        KERYX_DB_HOST="localhost" \
        KERYX_DB_PORT="$TEST_DB_PORT" \
        KERYX_DB_NAME="keryx_test" \
        KERYX_DB_USER="keryx" \
        KERYX_DB_PASSWORD="keryx_test" \
        python3 -m pytest tests/api tests/integration \
            --ignore=tests/integration/test_fake_ib_smoke.py \
            --ignore=tests/integration/test_fake_ib_ibkr_client.py \
            --ignore=tests/integration/test_trade_mgmt_suite.py \
            --ignore=tests/integration/test_pending_trade_deletion_race.py \
            --ignore=tests/integration/test_htfmr_e2e.py \
            $PYTEST_OUTPUT $API_HTML "${PYTEST_ARGS[@]}"
    API_OUTPUT="$RT_OUTPUT"
    API_EXIT_CODE="$RT_CODE"
    echo "$API_OUTPUT"

    # Extract counts from pytest output
    if echo "$API_OUTPUT" | grep -q "passed"; then
        API_PASSED=$(echo "$API_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$API_OUTPUT" | grep -q "skipped"; then
        API_SKIPPED=$(echo "$API_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$API_OUTPUT" | grep -q "failed"; then
        API_FAILED=$(echo "$API_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi

    if [ "$API_EXIT_CODE" -ne 0 ]; then
        echo ""
        printf "${RED}ERROR: API tests failed.${NC}\n"
        exit 1
    fi
    printf "${GREEN}API tests passed.${NC}\n"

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
fi

# ============================================================================
# WEBHOOK TESTS
# ============================================================================
if [ "$RUN_WEBHOOK" = true ]; then
    start_test_stack redis-test webhook-test

    # Wait for webhook-test to be healthy
    printf "Waiting for webhook test container...\n"
    MAX_ATTEMPTS=15
    ATTEMPT=0
    while [ $ATTEMPT -lt $MAX_ATTEMPTS ]; do
        if curl -s --max-time 2 "http://localhost:8102/health" > /dev/null 2>&1; then
            printf "${GREEN}Webhook test container is ready.${NC}\n"
            break
        fi
        ATTEMPT=$((ATTEMPT + 1))
        if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
            printf "${RED}ERROR: Webhook test container failed to start.${NC}\n"
            echo "Check logs with: docker-compose -f $COMPOSE_FILE logs webhook-test"
            exit 1
        fi
        sleep 1
    done

    echo ""
    printf "Running webhook tests...\n"
    cd "$PROJECT_ROOT/apps/webhook"

    WEBHOOK_HTML=""
    if [ "$VERBOSE" = true ]; then
        WEBHOOK_HTML="--html=tests/report-webhook.html --self-contained-html"
    fi

    run_pytest_with_retry "Webhook tests" python3 -m pytest tests $PYTEST_OUTPUT $WEBHOOK_HTML "${PYTEST_ARGS[@]}"
    WEBHOOK_OUTPUT="$RT_OUTPUT"
    WEBHOOK_EXIT_CODE="$RT_CODE"
    echo "$WEBHOOK_OUTPUT"

    # Extract counts from pytest output
    if echo "$WEBHOOK_OUTPUT" | grep -q "passed"; then
        WEBHOOK_PASSED=$(echo "$WEBHOOK_OUTPUT" | grep -oE '[0-9]+ passed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$WEBHOOK_OUTPUT" | grep -q "skipped"; then
        WEBHOOK_SKIPPED=$(echo "$WEBHOOK_OUTPUT" | grep -oE '[0-9]+ skipped' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi
    if echo "$WEBHOOK_OUTPUT" | grep -q "failed"; then
        WEBHOOK_FAILED=$(echo "$WEBHOOK_OUTPUT" | grep -oE '[0-9]+ failed' | grep -oE '[0-9]+' | head -1 || echo 0)
    fi

    if [ "$WEBHOOK_EXIT_CODE" -ne 0 ]; then
        echo ""
        printf "${RED}ERROR: Webhook tests failed.${NC}\n"
        exit 1
    fi
    printf "${GREEN}Webhook tests passed.${NC}\n"
fi

# ============================================================================
# FRONTEND TESTS
# ============================================================================
if [ "$RUN_WEB" = true ]; then
    start_test_stack postgres-test api-test

    # Wait for test API to be healthy (frontend tests need it)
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

    echo ""
    printf "Running frontend tests...\n"
    cd "$PROJECT_ROOT/apps/web"

    # Use HTML reporter in verbose mode
    if [ "$VERBOSE" = true ]; then
        FRONTEND_OUTPUT=$(npm run test -- --reporter=verbose --reporter=html 2>&1) || true
    else
        FRONTEND_OUTPUT=$(npm run test 2>&1) || true
    fi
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
        printf "${RED}ERROR: Frontend tests failed.${NC}\n"
        exit 1
    fi

    printf "${GREEN}Frontend tests passed.${NC}\n"
fi

# ============================================================================
# SUMMARY
# ============================================================================
echo ""
echo "========================================"
printf "  ${GREEN}TEST RESULTS SUMMARY${NC}\n"
echo "========================================"
echo ""
printf "| %-15s | %-7s | %-7s | %-6s |\n" "Test Suite" "Passed" "Skipped" "Failed"
echo "|-----------------|---------|---------|--------|"

if [ "$RUN_UNIT" = true ]; then
    printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Unit Tests" "${UNIT_PASSED:-0}" "${UNIT_SKIPPED:-0}" "${UNIT_FAILED:-0}"
fi
if [ "$RUN_INTEGRATION" = true ]; then
    printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Integration" "${INTEGRATION_PASSED:-0}" "${INTEGRATION_SKIPPED:-0}" "${INTEGRATION_FAILED:-0}"
fi
if [ "$RUN_API" = true ]; then
    printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "API Tests" "${API_PASSED:-0}" "${API_SKIPPED:-0}" "${API_FAILED:-0}"
fi
if [ "$RUN_WEBHOOK" = true ]; then
    printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Webhook Tests" "${WEBHOOK_PASSED:-0}" "${WEBHOOK_SKIPPED:-0}" "${WEBHOOK_FAILED:-0}"
fi
if [ "$RUN_WEB" = true ]; then
    printf "| %-15s | ${GREEN}%-7s${NC} | ${YELLOW}%-7s${NC} | ${RED}%-6s${NC} |\n" "Frontend Tests" "${FRONTEND_PASSED:-0}" "${FRONTEND_SKIPPED:-0}" "${FRONTEND_FAILED:-0}"
fi
echo ""

if [ "$VERBOSE" = true ]; then
    echo "HTML Reports:"
    if [ "$RUN_UNIT" = true ]; then
        printf "  Unit:     ${GREEN}file://$PROJECT_ROOT/apps/api/tests/report-unit.html${NC}\n"
    fi
    if [ "$RUN_API" = true ]; then
        printf "  API:      ${GREEN}file://$PROJECT_ROOT/apps/api/tests/report-api.html${NC}\n"
    fi
    if [ "$RUN_WEBHOOK" = true ]; then
        printf "  Webhook:  ${GREEN}file://$PROJECT_ROOT/apps/webhook/tests/report-webhook.html${NC}\n"
    fi
    if [ "$RUN_WEB" = true ]; then
        printf "  Frontend: ${GREEN}cd apps/web && npx vite preview --outDir html${NC} (then open http://localhost:4173)\n"
    fi
    echo ""
fi

printf "${GREEN}All checks passed.${NC}\n"

# Write marker for content-hash skip (only when no -k filter was used)
HAS_K_FILTER=false
for arg in "${PYTEST_ARGS[@]}"; do
    [ "$arg" = "-k" ] && HAS_K_FILTER=true
done

if [ "$HAS_K_FILTER" = false ]; then
    # Hash STAGED changes only (--cached), matching run-tests-smart.sh's
    # content_hash(): the pre-commit hook evaluates the marker against a
    # staged-only tree (it stashes unstaged changes first), so the seed must be
    # keyed the same way. Using `diff HEAD` here would fold in unstaged files
    # (a stray edit, another session's work) that the hook never sees → marker
    # miss → the whole suite re-runs inside the commit.
    HASH=$(git -C "$PROJECT_ROOT" diff --cached -- apps/ 2>/dev/null | shasum -a 256 | cut -d' ' -f1)

    # Merge with existing cached suites if hash matches
    EXISTING_SUITES=""
    if [ -f "$MARKER_FILE" ]; then
        SAVED_HASH=$(head -1 "$MARKER_FILE")
        if [ "$SAVED_HASH" = "$HASH" ]; then
            EXISTING_SUITES=$(tail -n +2 "$MARKER_FILE" | tr '\n' ' ')
        fi
    fi

    # Write hash on line 1, then deduplicated suite names
    {
        echo "$HASH"
        {
            for s in $EXISTING_SUITES; do echo "$s"; done
            [ "$RUN_UNIT" = true ] && echo "unit"
            [ "$RUN_INTEGRATION" = true ] && echo "integration"
            [ "$RUN_API" = true ] && echo "api"
            [ "$RUN_WEBHOOK" = true ] && echo "webhook"
            [ "$RUN_WEB" = true ] && echo "web"
        } | sort -u
    } > "$MARKER_FILE"
fi

# Explicit cleanup (unset trap first to avoid duplicate cleanup message)
trap - EXIT
cleanup
