#!/bin/bash
# Smart pre-commit test wrapper with two optimizations:
#
# 1. Content-hash skip: if tests already passed for the exact same code
#    changes, skip entirely (avoids running tests twice when you already
#    verified with /test:api before committing).
#
# 2. File-scope detection: only run test suites relevant to changed files
#    (e.g., frontend-only changes don't spin up backend test containers).

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
MARKER_FILE="$PROJECT_ROOT/.tests-passed"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

# Content hash of STAGED app changes relative to HEAD.
#
# Must be --cached (staged-only), not `diff HEAD` (staged+unstaged): pre-commit
# stashes unstaged changes before hooks run, so by the time this executes the
# only changes left are staged. The seeder (run-tests.sh) runs WITH unstaged
# changes present. If both used `diff HEAD`, any unstaged file (a stray edit,
# another session's work) would make the seeded hash differ from the hash seen
# here → marker miss → full re-run inside the commit. Keying on the staged index
# makes the two agree regardless of unstaged noise and of pre-commit's stashing.
content_hash() {
    git -C "$PROJECT_ROOT" diff --cached -- apps/ 2>/dev/null | shasum -a 256 | cut -d' ' -f1
}

# Read cached suites from marker file for a given hash.
# Sets CACHED_SUITES (space-separated).
read_marker() {
    CACHED_SUITES=""
    [ -f "$MARKER_FILE" ] || return 0
    local saved_hash
    saved_hash=$(head -1 "$MARKER_FILE")
    [ "$saved_hash" = "$1" ] || return 0
    CACHED_SUITES=$(tail -n +2 "$MARKER_FILE" | tr '\n' ' ')
}

# Determine which test suites are needed based on staged files.
detect_needed_suites() {
    NEED_UNIT=false
    NEED_INTEGRATION=false
    NEED_API=false
    NEED_WEBHOOK=false
    NEED_WEB=false

    local staged_files
    staged_files=$(git -C "$PROJECT_ROOT" diff --cached --name-only 2>/dev/null)

    while IFS= read -r file; do
        case "$file" in
            apps/api/*|apps/shared/*) NEED_UNIT=true; NEED_API=true; NEED_INTEGRATION=true ;;
            apps/webhook/*)           NEED_WEBHOOK=true ;;
            apps/web/*)               NEED_WEB=true ;;
        esac
    done <<< "$staged_files"
}

# --- Main ---

HASH=$(content_hash)
read_marker "$HASH"
detect_needed_suites

# Build flags for suites that are needed but not yet cached
FLAGS=""
if $NEED_UNIT        && [[ ! " $CACHED_SUITES " == *" unit "*        ]]; then FLAGS="$FLAGS --unit"; fi
if $NEED_INTEGRATION && [[ ! " $CACHED_SUITES " == *" integration "* ]]; then FLAGS="$FLAGS --integration"; fi
if $NEED_API         && [[ ! " $CACHED_SUITES " == *" api "*         ]]; then FLAGS="$FLAGS --api"; fi
if $NEED_WEBHOOK     && [[ ! " $CACHED_SUITES " == *" webhook "*     ]]; then FLAGS="$FLAGS --webhook"; fi
if $NEED_WEB         && [[ ! " $CACHED_SUITES " == *" web "*         ]]; then FLAGS="$FLAGS --web"; fi

if [ -z "$FLAGS" ]; then
    if $NEED_UNIT || $NEED_INTEGRATION || $NEED_API || $NEED_WEBHOOK || $NEED_WEB; then
        printf "${GREEN}All required tests already passed for these changes. Skipping.${NC}\n"
    else
        printf "${YELLOW}No test-relevant files changed. Skipping tests.${NC}\n"
    fi
    exit 0
fi

printf "Scoped test suites:%s\n" "$FLAGS"
"$SCRIPT_DIR/run-tests.sh" $FLAGS
