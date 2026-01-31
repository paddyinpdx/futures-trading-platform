#!/bin/bash
# Update OpenAPI spec - tries running API first, falls back to Python generation
# This ensures the committed spec matches the actual API

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
API_DIR="$PROJECT_ROOT/apps/api"

API_URL="http://localhost:8000/openapi.json"
ROOT_SPEC="$PROJECT_ROOT/openapi.json"
DOCS_SPEC="$PROJECT_ROOT/docs-site/static/api/openapi.json"

# Color codes
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

fetch_from_api() {
    # Try to fetch from running API (faster and more accurate)
    if curl -s --max-time 2 "http://localhost:8000/health" > /dev/null 2>&1; then
        curl -s "$API_URL" -o "$ROOT_SPEC.tmp"
        if python3 -c "import json; json.load(open('$ROOT_SPEC.tmp'))" 2>/dev/null; then
            mv "$ROOT_SPEC.tmp" "$ROOT_SPEC"
            return 0
        fi
        rm -f "$ROOT_SPEC.tmp"
    fi
    return 1
}

generate_from_code() {
    # Generate from code when API isn't running
    cd "$API_DIR"
    python3 scripts/generate_openapi.py --output "$ROOT_SPEC" 2>/dev/null
    return $?
}

echo "Updating OpenAPI spec..."

# Try API first, fall back to code generation
if fetch_from_api; then
    printf "${GREEN}Fetched from running API.${NC}\n"
elif generate_from_code; then
    printf "${YELLOW}Generated from code (API not running).${NC}\n"
else
    printf "${RED}ERROR: Failed to generate OpenAPI spec.${NC}\n"
    exit 1
fi

# Validate the generated spec
if ! python3 -c "import json; json.load(open('$ROOT_SPEC'))" 2>/dev/null; then
    printf "${RED}ERROR: Generated spec is not valid JSON.${NC}\n"
    exit 1
fi

# Copy to docs-site location
cp "$ROOT_SPEC" "$DOCS_SPEC"

# Check if files changed and add to commit
CHANGED=false
if ! git diff --quiet "$ROOT_SPEC" 2>/dev/null; then
    CHANGED=true
    git add "$ROOT_SPEC"
fi
if ! git diff --quiet "$DOCS_SPEC" 2>/dev/null; then
    CHANGED=true
    git add "$DOCS_SPEC"
fi

if [ "$CHANGED" = true ]; then
    printf "${GREEN}OpenAPI spec updated and staged.${NC}\n"
else
    printf "${GREEN}OpenAPI spec is up to date.${NC}\n"
fi
