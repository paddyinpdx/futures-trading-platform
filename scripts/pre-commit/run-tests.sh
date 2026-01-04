#!/bin/bash
# Run API tests before commit
# Requires the API container to be running

set -e

API_URL="http://localhost:8000/health"
TESTS_DIR="apps/api/tests/api"

# Check if API is running
if ! curl -s --max-time 2 "$API_URL" > /dev/null 2>&1; then
    echo "ERROR: API container is not running. Start it with: docker-compose up -d api"
    echo "Skipping tests - commit will proceed but tests were not run."
    echo ""
    echo "To enforce tests, ensure the API container is running before committing."
    exit 0  # Don't block commit, but warn
fi

echo "Running API tests..."
cd apps/api

# Run tests with minimal output for speed
python3 -m pytest tests/api -q --tb=short

if [ $? -ne 0 ]; then
    echo ""
    echo "ERROR: Tests failed. Fix the issues before committing."
    exit 1
fi

echo "All tests passed."
