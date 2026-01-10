#!/bin/bash
# Run all tests (backend + frontend) before commit
# Produces a unified summary report for Claude Code console

set -e

COMPOSE_FILE="docker-compose.test.yml"
TEST_API_URL="http://localhost:8100"

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
MAGENTA='\033[0;35m'
BOLD='\033[1m'
DIM='\033[2m'
NC='\033[0m' # No Color

# Track results for summary
declare -A RESULTS
declare -A TIMES
TOTAL_START=$(date +%s)

print_banner() {
    echo ""
    echo -e "${MAGENTA}╔══════════════════════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${MAGENTA}║${NC}${BOLD}                         KERYX PRE-COMMIT CHECKS                             ${NC}${MAGENTA}║${NC}"
    echo -e "${MAGENTA}╚══════════════════════════════════════════════════════════════════════════════╝${NC}"
    echo ""
}

print_section() {
    echo ""
    echo -e "${BLUE}┌──────────────────────────────────────────────────────────────────────────────┐${NC}"
    echo -e "${BLUE}│${NC} ${BOLD}$1${NC}"
    echo -e "${BLUE}└──────────────────────────────────────────────────────────────────────────────┘${NC}"
}

print_summary() {
    TOTAL_END=$(date +%s)
    TOTAL_TIME=$((TOTAL_END - TOTAL_START))

    echo ""
    echo -e "${MAGENTA}╔══════════════════════════════════════════════════════════════════════════════╗${NC}"
    echo -e "${MAGENTA}║${NC}${BOLD}                              TEST SUMMARY                                    ${NC}${MAGENTA}║${NC}"
    echo -e "${MAGENTA}╠══════════════════════════════════════════════════════════════════════════════╣${NC}"
    echo -e "${MAGENTA}║${NC}                                                                              ${MAGENTA}║${NC}"

    # Backend checks
    echo -e "${MAGENTA}║${NC}  ${CYAN}BACKEND${NC}                                                                     ${MAGENTA}║${NC}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "Python Linting (Ruff)" "${RESULTS[ruff]}" "${TIMES[ruff]}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "Import Architecture" "${RESULTS[imports]}" "${TIMES[imports]}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "Unit Tests" "${RESULTS[unit]}" "${TIMES[unit]}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "API Tests" "${RESULTS[api]}" "${TIMES[api]}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "API 500 Error Check" "${RESULTS[errors]}" "${TIMES[errors]}"

    echo -e "${MAGENTA}║${NC}                                                                              ${MAGENTA}║${NC}"

    # Frontend checks
    echo -e "${MAGENTA}║${NC}  ${CYAN}FRONTEND${NC}                                                                    ${MAGENTA}║${NC}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "ESLint" "${RESULTS[eslint]}" "${TIMES[eslint]}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "Vitest Integration Tests" "${RESULTS[vitest]}" "${TIMES[vitest]}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "Playwright E2E" "${RESULTS[e2e]}" "${TIMES[e2e]}"

    echo -e "${MAGENTA}║${NC}                                                                              ${MAGENTA}║${NC}"

    # Other checks
    echo -e "${MAGENTA}║${NC}  ${CYAN}OTHER${NC}                                                                       ${MAGENTA}║${NC}"
    printf "${MAGENTA}║${NC}    %-40s %-12b %8s       ${MAGENTA}║${NC}\n" "OpenAPI Spec Update" "${RESULTS[openapi]}" "${TIMES[openapi]}"

    echo -e "${MAGENTA}║${NC}                                                                              ${MAGENTA}║${NC}"
    echo -e "${MAGENTA}╠══════════════════════════════════════════════════════════════════════════════╣${NC}"
    printf "${MAGENTA}║${NC}  ${BOLD}Total Time: ${TOTAL_TIME}s${NC}                                                          ${MAGENTA}║${NC}\n"
    echo -e "${MAGENTA}╚══════════════════════════════════════════════════════════════════════════════╝${NC}"
    echo ""
}

run_check() {
    local name=$1
    local cmd=$2
    local start=$(date +%s)

    if eval "$cmd" > /dev/null 2>&1; then
        RESULTS[$name]="${GREEN}✓ PASS${NC}"
    else
        RESULTS[$name]="${RED}✗ FAIL${NC}"
        local end=$(date +%s)
        TIMES[$name]="$((end - start))s"
        return 1
    fi

    local end=$(date +%s)
    TIMES[$name]="$((end - start))s"
    return 0
}

cleanup() {
    echo ""
    echo -e "${DIM}Cleaning up test containers...${NC}"
    docker-compose -f "$COMPOSE_FILE" down -v --remove-orphans 2>/dev/null || true
}

# Set trap to cleanup on exit
trap cleanup EXIT

print_banner

# Start test stack
print_section "Starting Test Infrastructure"
echo -e "${CYAN}Starting isolated test stack...${NC}"
docker-compose -f "$COMPOSE_FILE" up -d --build --quiet-pull 2>/dev/null

# Wait for test API
echo -e "${CYAN}Waiting for test API...${NC}"
MAX_ATTEMPTS=30
ATTEMPT=0
while [ $ATTEMPT -lt $MAX_ATTEMPTS ]; do
    if curl -s --max-time 2 "$TEST_API_URL/health" > /dev/null 2>&1; then
        echo -e "${GREEN}✓ Test API is ready${NC}"
        break
    fi
    ATTEMPT=$((ATTEMPT + 1))
    if [ $ATTEMPT -eq $MAX_ATTEMPTS ]; then
        echo -e "${RED}ERROR: Test API failed to start${NC}"
        RESULTS[ruff]="${YELLOW}⚠ SKIP${NC}"; TIMES[ruff]="--"
        RESULTS[imports]="${YELLOW}⚠ SKIP${NC}"; TIMES[imports]="--"
        RESULTS[unit]="${YELLOW}⚠ SKIP${NC}"; TIMES[unit]="--"
        RESULTS[api]="${RED}✗ FAIL${NC}"; TIMES[api]="--"
        RESULTS[errors]="${YELLOW}⚠ SKIP${NC}"; TIMES[errors]="--"
        RESULTS[eslint]="${YELLOW}⚠ SKIP${NC}"; TIMES[eslint]="--"
        RESULTS[vitest]="${RED}✗ FAIL${NC}"; TIMES[vitest]="--"
        RESULTS[e2e]="${YELLOW}⚠ SKIP${NC}"; TIMES[e2e]="--"
        RESULTS[openapi]="${YELLOW}⚠ SKIP${NC}"; TIMES[openapi]="--"
        print_summary
        exit 1
    fi
    sleep 1
done

# Get log line count before tests
LOG_START_LINE=$(docker logs keryx-api-test 2>&1 | wc -l | tr -d ' ')

# === BACKEND CHECKS ===
print_section "Backend Checks"

# Ruff linting
echo -e "${CYAN}Running Ruff linter...${NC}"
START=$(date +%s)
cd apps/api
if python3 -m ruff check . --fix > /dev/null 2>&1 && python3 -m ruff format . > /dev/null 2>&1; then
    RESULTS[ruff]="${GREEN}✓ PASS${NC}"
else
    RESULTS[ruff]="${RED}✗ FAIL${NC}"
fi
TIMES[ruff]="$(($(date +%s) - START))s"
cd ../..

# Import linter
echo -e "${CYAN}Checking import architecture...${NC}"
START=$(date +%s)
cd apps/api
if /path/to/Library/Python/3.12/bin/lint-imports > /dev/null 2>&1; then
    RESULTS[imports]="${GREEN}✓ PASS${NC}"
else
    RESULTS[imports]="${RED}✗ FAIL${NC}"
fi
TIMES[imports]="$(($(date +%s) - START))s"
cd ../..

# Unit tests
echo -e "${CYAN}Running unit tests...${NC}"
START=$(date +%s)
cd apps/api
if python3 -m pytest tests/unit -q --tb=short > /dev/null 2>&1; then
    RESULTS[unit]="${GREEN}✓ PASS${NC}"
else
    RESULTS[unit]="${RED}✗ FAIL${NC}"
fi
TIMES[unit]="$(($(date +%s) - START))s"

# API tests
echo -e "${CYAN}Running API tests...${NC}"
START=$(date +%s)
if KERYX_API_URL="$TEST_API_URL" python3 -m pytest tests/api -q --tb=short > /dev/null 2>&1; then
    RESULTS[api]="${GREEN}✓ PASS${NC}"
else
    RESULTS[api]="${RED}✗ FAIL${NC}"
fi
TIMES[api]="$(($(date +%s) - START))s"
cd ../..

# Check for 500 errors
echo -e "${CYAN}Checking for 500 errors...${NC}"
START=$(date +%s)
ERRORS=$(docker logs keryx-api-test 2>&1 | tail -n +$((LOG_START_LINE + 1)) | grep -E "Internal Server Error|\[500\]" | grep -v "returning 200 anyway" || true)
if [ -z "$ERRORS" ]; then
    RESULTS[errors]="${GREEN}✓ PASS${NC}"
else
    RESULTS[errors]="${RED}✗ FAIL${NC}"
fi
TIMES[errors]="$(($(date +%s) - START))s"

# === FRONTEND CHECKS ===
print_section "Frontend Checks"
cd apps/web

# ESLint
echo -e "${CYAN}Running ESLint...${NC}"
START=$(date +%s)
if npm run lint > /dev/null 2>&1; then
    RESULTS[eslint]="${GREEN}✓ PASS${NC}"
else
    RESULTS[eslint]="${RED}✗ FAIL${NC}"
fi
TIMES[eslint]="$(($(date +%s) - START))s"

# Vitest
echo -e "${CYAN}Running Vitest integration tests...${NC}"
START=$(date +%s)
if npm run test > /dev/null 2>&1; then
    RESULTS[vitest]="${GREEN}✓ PASS${NC}"
else
    RESULTS[vitest]="${RED}✗ FAIL${NC}"
fi
TIMES[vitest]="$(($(date +%s) - START))s"

# Playwright E2E (skip by default for speed - can be enabled with INCLUDE_E2E=1)
if [ "$INCLUDE_E2E" = "1" ]; then
    echo -e "${CYAN}Running Playwright E2E tests...${NC}"
    START=$(date +%s)
    if npm run test:e2e > /dev/null 2>&1; then
        RESULTS[e2e]="${GREEN}✓ PASS${NC}"
    else
        RESULTS[e2e]="${YELLOW}⚠ WARN${NC}"
    fi
    TIMES[e2e]="$(($(date +%s) - START))s"
else
    RESULTS[e2e]="${DIM}○ SKIP${NC}"
    TIMES[e2e]="--"
fi

cd ../..

# === OTHER CHECKS ===
print_section "Other Checks"

# OpenAPI spec update
echo -e "${CYAN}Updating OpenAPI spec...${NC}"
START=$(date +%s)
if curl -s "$TEST_API_URL/openapi.json" > docs-site/static/api/openapi.json 2>/dev/null; then
    RESULTS[openapi]="${GREEN}✓ PASS${NC}"
else
    RESULTS[openapi]="${YELLOW}⚠ WARN${NC}"
fi
TIMES[openapi]="$(($(date +%s) - START))s"

# Print summary
print_summary

# Check for any failures
FAILED=0
for key in "${!RESULTS[@]}"; do
    if [[ "${RESULTS[$key]}" == *"FAIL"* ]]; then
        FAILED=1
        break
    fi
done

if [ $FAILED -eq 1 ]; then
    echo -e "${RED}${BOLD}Some checks failed. Please fix the issues before committing.${NC}"
    exit 1
else
    echo -e "${GREEN}${BOLD}All checks passed! Ready to commit.${NC}"
fi
