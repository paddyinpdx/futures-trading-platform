#!/bin/bash
# Generate PNG/SVG diagrams from PlantUML files
# Uses Docker if plantuml is not installed locally

set -e

DIAGRAMS_DIR="diagrams"
OUTPUT_FORMAT="svg"  # svg is better for documentation (scalable, smaller)

# Check if any .puml files exist
PUML_FILES=$(find "$DIAGRAMS_DIR" -name "*.puml" 2>/dev/null)
if [ -z "$PUML_FILES" ]; then
    echo "No PlantUML files found in $DIAGRAMS_DIR"
    exit 0
fi

# Check for plantuml
GENERATE_RESULT=0
if command -v plantuml &> /dev/null; then
    echo "Generating diagrams with local plantuml..."
    plantuml -t$OUTPUT_FORMAT "$DIAGRAMS_DIR"/*.puml || GENERATE_RESULT=$?
elif command -v docker &> /dev/null; then
    echo "Generating diagrams with Docker..."
    docker run --rm -v "$(pwd)/$DIAGRAMS_DIR:/data" plantuml/plantuml:latest -t$OUTPUT_FORMAT /data/*.puml || GENERATE_RESULT=$?
else
    echo "WARNING: Neither plantuml nor docker available. Diagrams not generated."
    echo "Install plantuml: brew install plantuml"
    echo "Or use Docker: docker pull plantuml/plantuml"
    exit 0  # Don't block commit
fi

if [ $GENERATE_RESULT -ne 0 ]; then
    echo "WARNING: PlantUML had errors. Some diagrams may not have been generated."
    echo "Fix the .puml syntax errors to generate all diagrams."
    # Don't block commit for diagram errors - they're documentation, not code
fi

# Check if any diagrams were generated/updated
GENERATED_FILES=$(find "$DIAGRAMS_DIR" -name "*.$OUTPUT_FORMAT" -newer "$DIAGRAMS_DIR"/*.puml 2>/dev/null || true)
if [ -n "$GENERATED_FILES" ]; then
    echo "Adding updated diagrams to commit..."
    git add "$DIAGRAMS_DIR"/*.$OUTPUT_FORMAT 2>/dev/null || true
fi

echo "Diagram generation complete."
