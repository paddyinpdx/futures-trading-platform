#!/usr/bin/env python3
"""
Generate OpenAPI spec from FastAPI app without running the server.

This script handles the issue of log messages from service initialization
(particularly TTS) polluting stdout when importing the app.

Usage:
    python3 scripts/generate_openapi.py > openapi.json
    python3 scripts/generate_openapi.py --output /path/to/openapi.json
"""

import argparse
import io
import json
import sys
from pathlib import Path

# Add the API directory to Python path for imports
SCRIPT_DIR = Path(__file__).parent.resolve()
API_DIR = SCRIPT_DIR.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))


def generate_openapi() -> dict:
    """Generate OpenAPI spec, capturing any stdout pollution during import."""
    # Capture stdout during import to avoid log messages in output
    old_stdout = sys.stdout
    sys.stdout = io.StringIO()

    try:
        from main import app

        openapi_spec = app.openapi()
    finally:
        # Restore stdout
        sys.stdout = old_stdout

    return openapi_spec


def main():
    parser = argparse.ArgumentParser(description="Generate OpenAPI spec from FastAPI app")
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        help="Output file path (default: stdout)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check if existing file matches generated spec (exit 1 if different)",
    )
    args = parser.parse_args()

    spec = generate_openapi()
    spec_json = json.dumps(spec, indent=2)

    if args.check and args.output:
        # Check mode: compare with existing file
        output_path = Path(args.output)
        if not output_path.exists():
            print(f"ERROR: {args.output} does not exist", file=sys.stderr)
            sys.exit(1)

        existing = output_path.read_text()
        if existing.strip() != spec_json.strip():
            print(f"ERROR: {args.output} is out of sync with generated spec", file=sys.stderr)
            print("Run: python3 scripts/generate_openapi.py --output openapi.json", file=sys.stderr)
            sys.exit(1)

        print(f"OK: {args.output} is up to date")
        sys.exit(0)

    if args.output:
        Path(args.output).write_text(spec_json + "\n")
        print(f"Generated: {args.output}", file=sys.stderr)
    else:
        print(spec_json)


if __name__ == "__main__":
    main()
