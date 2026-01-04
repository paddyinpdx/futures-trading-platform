#!/bin/bash
# Update OpenAPI spec from running API
# This ensures the committed spec matches the actual API

set -e

API_URL="http://localhost:8000/openapi.json"
OUTPUT_FILE="docs-site/static/api/openapi.json"

# Check if API is running
if ! curl -s --max-time 2 "http://localhost:8000/health" > /dev/null 2>&1; then
    echo "WARNING: API container is not running. OpenAPI spec not updated."
    exit 0  # Don't block commit
fi

echo "Updating OpenAPI spec..."

# Fetch and save the OpenAPI spec
curl -s "$API_URL" -o "$OUTPUT_FILE.tmp"

# Check if the file is valid JSON
if ! python3 -c "import json; json.load(open('$OUTPUT_FILE.tmp'))" 2>/dev/null; then
    echo "ERROR: Invalid JSON received from API"
    rm -f "$OUTPUT_FILE.tmp"
    exit 1
fi

# Move temp file to final location
mv "$OUTPUT_FILE.tmp" "$OUTPUT_FILE"

# Check if the file changed
if git diff --quiet "$OUTPUT_FILE" 2>/dev/null; then
    echo "OpenAPI spec is up to date."
else
    echo "OpenAPI spec updated. Adding to commit..."
    git add "$OUTPUT_FILE"
fi
