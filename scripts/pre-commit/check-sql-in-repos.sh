#!/bin/bash
# Check that SQL queries are only in repositories (not services/utils)
#
# This enforces the architecture rule: all SQL goes through repositories.
# Services and utils should call repository methods, not execute SQL directly.

set -e

cd "$(dirname "$0")/../../apps/api"

# SQL patterns to look for (case-insensitive)
SQL_PATTERNS='(SELECT\s+.*\s+FROM|INSERT\s+INTO|UPDATE\s+.*\s+SET|DELETE\s+FROM|CREATE\s+TABLE|DROP\s+TABLE|ALTER\s+TABLE)'

# Directories that should NOT contain SQL
FORBIDDEN_DIRS="services utils core handlers subscribers schedulers routers"

# Files/patterns to exclude (tests can have SQL for setup, conftest, etc.)
EXCLUDE_PATTERNS="__pycache__|\.pyc|test_|conftest\.py"

violations=0

for dir in $FORBIDDEN_DIRS; do
    if [ -d "$dir" ]; then
        # Use grep with extended regex, CASE-SENSITIVE, recursive
        # SQL keywords in code are uppercase (SELECT, INSERT INTO, etc.)
        # This avoids false positives from natural English in docstrings/comments
        # (e.g., "Update a trading profile's settings")
        matches=$(grep -rlE "$SQL_PATTERNS" "$dir" 2>/dev/null | grep -vE "$EXCLUDE_PATTERNS" || true)

        if [ -n "$matches" ]; then
            echo "❌ SQL found outside repositories:"
            echo "$matches" | while read -r file; do
                echo "   $file"
                # Show the actual SQL for context (first match only)
                grep -hE "$SQL_PATTERNS" "$file" 2>/dev/null | head -3 | sed 's/^/      /'
            done
            violations=1
        fi
    fi
done

if [ $violations -eq 1 ]; then
    echo ""
    echo "Fix: Move SQL queries to the appropriate repository in repositories/"
    echo "     Services should call repository methods, not execute SQL directly."
    exit 1
fi

echo "✓ No SQL outside repositories"
exit 0
