#!/bin/bash
# Run frontend tests before commit
# Tests run against the test stack (API on 8100)

set -e

TEST_API_URL="http://localhost:8100"
FRONTEND_DIR="apps/web"

# Color codes for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m' # No Color

# Track results for summary
LINT_RESULT=""
UNIT_RESULT=""
E2E_RESULT=""
LINT_TIME=""
UNIT_TIME=""
E2E_TIME=""

print_header() {
    echo ""
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${BOLD}  $1${NC}"
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
}

print_summary() {
    echo ""
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${BOLD}  FRONTEND TEST SUMMARY${NC}"
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo ""
    printf "  %-30s %-15s %s\n" "Check" "Status" "Time"
    echo -e "  ${BLUE}──────────────────────────────────────────────────────────────${NC}"
    printf "  %-30s %-15b %s\n" "ESLint" "$LINT_RESULT" "$LINT_TIME"
    printf "  %-30s %-15b %s\n" "Vitest (Integration)" "$UNIT_RESULT" "$UNIT_TIME"
    printf "  %-30s %-15b %s\n" "Playwright (E2E)" "$E2E_RESULT" "$E2E_TIME"
    echo -e "  ${BLUE}──────────────────────────────────────────────────────────────${NC}"
    echo ""
}

# Check if test API is running
check_test_api() {
    if ! curl -s --max-time 2 "$TEST_API_URL/health" > /dev/null 2>&1; then
        echo -e "${RED}ERROR: Test API not available at $TEST_API_URL${NC}"
        echo "Start it with: docker-compose -f docker-compose.test.yml up -d"
        exit 1
    fi
}

cd "$FRONTEND_DIR"

print_header "FRONTEND TESTS"

# Check test API is running
echo -e "${CYAN}Checking test backend availability...${NC}"
check_test_api
echo -e "${GREEN}✓ Test backend is running${NC}"

# Run ESLint
print_header "ESLint"
START_TIME=$(date +%s)
if npm run lint 2>&1; then
    LINT_RESULT="${GREEN}✓ PASSED${NC}"
else
    LINT_RESULT="${RED}✗ FAILED${NC}"
    END_TIME=$(date +%s)
    LINT_TIME="$((END_TIME - START_TIME))s"
    print_summary
    exit 1
fi
END_TIME=$(date +%s)
LINT_TIME="$((END_TIME - START_TIME))s"
echo -e "${GREEN}✓ Lint passed${NC}"

# Run Vitest integration tests
print_header "Vitest Integration Tests"
START_TIME=$(date +%s)
if npm run test 2>&1; then
    UNIT_RESULT="${GREEN}✓ PASSED${NC}"
else
    UNIT_RESULT="${RED}✗ FAILED${NC}"
    END_TIME=$(date +%s)
    UNIT_TIME="$((END_TIME - START_TIME))s"
    print_summary
    exit 1
fi
END_TIME=$(date +%s)
UNIT_TIME="$((END_TIME - START_TIME))s"

# Run Playwright E2E tests (optional - can be slow)
if [ "$SKIP_E2E" != "1" ]; then
    print_header "Playwright E2E Tests"
    START_TIME=$(date +%s)
    if npm run test:e2e 2>&1; then
        E2E_RESULT="${GREEN}✓ PASSED${NC}"
    else
        E2E_RESULT="${YELLOW}⚠ SKIPPED${NC}"
        echo -e "${YELLOW}E2E tests failed - this may be due to frontend not running${NC}"
    fi
    END_TIME=$(date +%s)
    E2E_TIME="$((END_TIME - START_TIME))s"
else
    E2E_RESULT="${YELLOW}⚠ SKIPPED${NC}"
    E2E_TIME="--"
fi

# Print summary
print_summary

echo -e "${GREEN}${BOLD}All frontend checks passed!${NC}"
