#!/usr/bin/env python3
"""Parse a pytest JUnit XML and emit/inspect a TWS-run receipt.

Two modes:

  write   Parse pytest's --junit-xml output and write a JSON receipt to
          .tws-run-receipts/last.json. Refuses to write the receipt if any
          test was skipped or failed — receipts represent a clean pass over
          the full TWS suite.

  check   Read .tws-run-receipts/last.json and verify it covers the staged
          IBKR-relevant changes. Called by the pre-commit hook. Prints a
          remediation message and exits non-zero on coverage failure.

The receipt schema is intentionally small:

    {
      "head_sha":   "<git HEAD at time of run>",
      "ran_at":     "<ISO-8601 UTC>",
      "test_files": ["test_bracket_lifecycle.py", ...],
      "tests_passed": N,
      "command":    "pytest ... --tws ..."
    }
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RECEIPT_PATH = REPO_ROOT / ".tws-run-receipts" / "last.json"
TWS_TEST_DIR = REPO_ROOT / "apps/api/tests/tws"
TRIGGER_PATHS_FILE = REPO_ROOT / "scripts/pre-commit/tws-trigger-paths.txt"
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


class _RefUnreachable(Exception):
    """Raised by `_files_changed_since` when its base ref no longer exists."""


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    return subprocess.check_output(cmd, cwd=cwd or REPO_ROOT, text=True).strip()


def _git_head() -> str:
    return _run(["git", "rev-parse", "HEAD"])


def _list_tws_test_files() -> set[str]:
    """All test_*.py files under apps/api/tests/tws — basenames only.

    Used to verify the run was the FULL suite, not a subset.
    """
    return {p.name for p in TWS_TEST_DIR.glob("test_*.py")}


def _parse_junit(xml_path: Path) -> dict:
    """Walk JUnit XML and return per-test outcomes."""
    if not xml_path.exists():
        sys.exit(f"junit xml not found at {xml_path}")
    tree = ET.parse(xml_path)
    root = tree.getroot()
    testcases = root.iter("testcase")
    passed: list[str] = []
    skipped: list[tuple[str, str]] = []
    failed: list[tuple[str, str]] = []
    test_files: set[str] = set()
    for case in testcases:
        classname = case.get("classname") or ""
        name = case.get("name") or ""
        file_attr = case.get("file") or ""
        if file_attr:
            test_files.add(Path(file_attr).name)
        elif classname:
            # classname looks like tests.tws.test_pending_broker_lifecycle
            tail = classname.rsplit(".", 1)[-1]
            if tail.startswith("test_"):
                test_files.add(tail + ".py")
        full = f"{classname}::{name}"
        skip = case.find("skipped")
        fail = case.find("failure") or case.find("error")
        if skip is not None:
            skipped.append((full, skip.get("message") or ""))
        elif fail is not None:
            failed.append((full, fail.get("message") or ""))
        else:
            passed.append(full)
    return {
        "passed": passed,
        "skipped": skipped,
        "failed": failed,
        "test_files": sorted(test_files),
    }


def cmd_write(args: argparse.Namespace) -> int:
    xml_path = Path(args.junit_xml)
    outcomes = _parse_junit(xml_path)

    if outcomes["failed"]:
        print(f"REFUSING to write TWS receipt: {len(outcomes['failed'])} test(s) failed:")
        for name, msg in outcomes["failed"]:
            print(f"  - {name}: {msg.splitlines()[0] if msg else '(no message)'}")
        return 1
    if outcomes["skipped"]:
        print(f"REFUSING to write TWS receipt: {len(outcomes['skipped'])} test(s) skipped:")
        for name, msg in outcomes["skipped"]:
            print(f"  - {name}: {msg or '(no reason)'}")
        print(
            "\nReceipt requires a FULL pass with no skips. If TWS wasn't reachable,\n"
            "start TWS and rerun. If a test is genuinely no-longer-relevant, delete\n"
            "or mark it xfail with an explicit reason — don't let it skip silently."
        )
        return 1

    expected_files = _list_tws_test_files()
    actual_files = set(outcomes["test_files"])
    missing = expected_files - actual_files
    if missing:
        print("REFUSING to write TWS receipt: pytest didn't run every test file:")
        for f in sorted(missing):
            print(f"  - {f}")
        print(
            "\nRun the full suite without `-k` filtering. The receipt represents a\n"
            "clean pass over ALL TWS files; a subset isn't enough."
        )
        return 1

    receipt = {
        "head_sha": _git_head(),
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "test_files": sorted(actual_files),
        "tests_passed": len(outcomes["passed"]),
        "command": args.command or "",
    }
    RECEIPT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT_PATH.write_text(json.dumps(receipt, indent=2) + "\n")
    print(
        f"TWS receipt written: {len(outcomes['passed'])} tests passed across "
        f"{len(actual_files)} files at {receipt['head_sha'][:8]}"
    )
    return 0


def _load_trigger_patterns() -> list[re.Pattern[str]]:
    """Read tws-trigger-paths.txt and return compiled ERE patterns."""
    if not TRIGGER_PATHS_FILE.exists():
        sys.exit(f"missing trigger-paths file at {TRIGGER_PATHS_FILE}")
    out: list[re.Pattern[str]] = []
    for ln in TRIGGER_PATHS_FILE.read_text().splitlines():
        s = ln.strip()
        if s and not s.startswith("#"):
            out.append(re.compile(s))
    return out


def _staged_files() -> list[str]:
    out = _run(["git", "diff", "--cached", "--name-only"])
    return [ln for ln in out.splitlines() if ln]


def _files_changed_since(ref: str) -> list[str]:
    """Files touched between `ref` and HEAD. Raises `_RefUnreachable` if ref is gone."""
    try:
        out = _run(["git", "diff", "--name-only", f"{ref}..HEAD"])
    except subprocess.CalledProcessError as e:
        raise _RefUnreachable(ref) from e
    return [ln for ln in out.splitlines() if ln]


def _matches_any(path: str, patterns: list[re.Pattern[str]]) -> bool:
    return any(p.search(path) for p in patterns)


def cmd_check(_args: argparse.Namespace) -> int:
    patterns = _load_trigger_patterns()
    staged_ibkr = [f for f in _staged_files() if _matches_any(f, patterns)]
    if not staged_ibkr:
        return 0

    if not RECEIPT_PATH.exists():
        print(
            "TWS coverage gate: no receipt exists at .tws-run-receipts/last.json.\n"
            "\nStaged IBKR-relevant files:\n"
            + "\n".join(f"  - {f}" for f in staged_ibkr)
            + "\n\nRun:  scripts/tws-run.sh\n"
            "Then retry the commit.\n"
            "Or use `git commit --no-verify` if you have a defensible reason."
        )
        return 1

    try:
        receipt = json.loads(RECEIPT_PATH.read_text())
    except json.JSONDecodeError as e:
        print(f"TWS coverage gate: receipt at {RECEIPT_PATH} is malformed ({e}).")
        print("Run scripts/tws-run.sh to regenerate.")
        return 1

    receipt_sha = receipt.get("head_sha", "")
    if not _SHA_RE.match(receipt_sha):
        print(f"TWS coverage gate: receipt has invalid head_sha {receipt_sha!r}. Regenerate.")
        return 1

    try:
        drifted = _files_changed_since(receipt_sha)
    except _RefUnreachable:
        print(
            f"TWS coverage gate: receipt SHA {receipt_sha[:8]} is unreachable\n"
            "from current HEAD (rebased or branch switched).\n"
            "Run scripts/tws-run.sh to regenerate."
        )
        return 1

    relevant_drifted = [f for f in drifted if _matches_any(f, patterns)]
    relevant_drifted += [f for f in staged_ibkr if f not in relevant_drifted]

    if not relevant_drifted:
        # Receipt covers everything IBKR-relevant currently staged or pushed since.
        return 0

    expected_files = _list_tws_test_files()
    actual_files = set(receipt.get("test_files") or [])
    missing_files = expected_files - actual_files
    if missing_files:
        print(
            f"TWS coverage gate: receipt at {receipt_sha[:8]} does not cover the\n"
            f"full TWS suite. Missing test files:\n"
            + "\n".join(f"  - {f}" for f in sorted(missing_files))
            + "\n\nRun scripts/tws-run.sh to regenerate."
        )
        return 1

    print(
        f"TWS coverage gate: IBKR-relevant files changed since receipt at\n"
        f"{receipt_sha[:8]} ({receipt.get('ran_at', '?')}):\n"
        + "\n".join(f"  - {f}" for f in relevant_drifted)
        + "\n\nRun scripts/tws-run.sh to regenerate the receipt, then retry.\n"
        "Or use `git commit --no-verify` if the changes are demonstrably\n"
        "test-only or otherwise can't affect broker behavior."
    )
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write", help="parse junit xml and write receipt")
    w.add_argument("--junit-xml", required=True)
    w.add_argument("--command", default="", help="record the pytest command for audit")
    w.set_defaults(func=cmd_write)
    c = sub.add_parser("check", help="pre-commit gate: verify receipt covers staged changes")
    c.set_defaults(func=cmd_check)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
