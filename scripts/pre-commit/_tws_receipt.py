#!/usr/bin/env python3
"""Parse a pytest JUnit XML and emit/inspect a TWS-run receipt.

Two modes:

  write   Parse pytest's --junit-xml output and write a JSON receipt to
          .tws-run-receipts/last.json. Refuses to write the receipt if any
          test was skipped or failed — receipts represent a clean pass over
          the full TWS suite. Records SHA-256 of every IBKR-relevant file
          in the working tree at receipt-write time.

  check   Read .tws-run-receipts/last.json and verify it covers the
          IBKR-relevant content that's about to be committed (= the index).
          Hashes each IBKR-relevant file in the index and compares against
          the receipt's recorded hashes. Pass iff every IBKR-relevant path
          is present in BOTH sets with identical SHA-256.

The receipt schema:

    {
      "head_sha":   "<git HEAD at time of run>",
      "ran_at":     "<ISO-8601 UTC>",
      "test_files": ["test_bracket_lifecycle.py", ...],
      "tests_passed": N,
      "command":    "pytest ... --tws ...",
      "file_hashes": {"apps/api/.../foo.py": "<sha256>", ...}
    }

The hash-based design means: once tests pass against a given snapshot of
IBKR code, the receipt remains valid for that exact snapshot indefinitely.
Any byte-level change to an IBKR-relevant file invalidates the receipt and
requires a fresh TWS run. A trivial whitespace edit is enough to invalidate
— that's by design. Test coverage that protects ordering invariants and
race-window timings can't be approximated by "looks similar"; the gate
either matches byte-exactly or it doesn't.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RECEIPT_PATH = REPO_ROOT / ".tws-run-receipts" / "last.json"
TWS_TEST_DIR = REPO_ROOT / "apps/api/tests/tws"
TRIGGER_PATHS_FILE = REPO_ROOT / "scripts/pre-commit/tws-trigger-paths.txt"
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    return subprocess.check_output(cmd, cwd=cwd or REPO_ROOT, text=True).strip()


def _run_bytes(cmd: list[str], cwd: Path | None = None) -> bytes:
    return subprocess.check_output(cmd, cwd=cwd or REPO_ROOT)


def _git_head() -> str:
    return _run(["git", "rev-parse", "HEAD"])


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _list_tws_test_files() -> set[str]:
    """All test_*.py files under apps/api/tests/tws — basenames only.

    Used to verify the run was the FULL suite, not a subset.
    """
    return {p.name for p in TWS_TEST_DIR.glob("test_*.py")}


def _test_file_for(classname: str, file_attr: str) -> str | None:
    """Map a junit testcase's classname/file attribute to a basename like test_x.py."""
    if file_attr:
        return Path(file_attr).name
    if classname:
        tail = classname.rsplit(".", 1)[-1]
        if tail.startswith("test_"):
            return tail + ".py"
    return None


def _parse_junit(xml_paths: list[Path]) -> dict:
    """Walk one or more JUnit XMLs and return merged per-test outcomes.

    When the same test appears in multiple XMLs, the LATEST one wins —
    supports the auto-rerun flow where a second run of just-failed files
    supersedes their first-run outcomes.
    """
    outcomes: dict[str, dict] = {}
    for xml_path in xml_paths:
        if not xml_path.exists():
            sys.exit(f"junit xml not found at {xml_path}")
        tree = ET.parse(xml_path)
        for case in tree.getroot().iter("testcase"):
            classname = case.get("classname") or ""
            name = case.get("name") or ""
            test_key = f"{classname}::{name}"
            file_basename = _test_file_for(classname, case.get("file") or "")
            skip = case.find("skipped")
            fail = case.find("failure") or case.find("error")
            if skip is not None:
                outcome = ("skipped", skip.get("message") or "")
            elif fail is not None:
                outcome = ("failed", fail.get("message") or "")
            else:
                outcome = ("passed", "")
            outcomes[test_key] = {
                "outcome": outcome[0],
                "message": outcome[1],
                "file": file_basename,
            }

    passed: list[str] = []
    skipped: list[tuple[str, str]] = []
    failed: list[tuple[str, str]] = []
    test_files: set[str] = set()
    for key, info in outcomes.items():
        if info["file"]:
            test_files.add(info["file"])
        if info["outcome"] == "passed":
            passed.append(key)
        elif info["outcome"] == "skipped":
            skipped.append((key, info["message"]))
        else:
            failed.append((key, info["message"]))
    return {
        "passed": passed,
        "skipped": skipped,
        "failed": failed,
        "test_files": sorted(test_files),
    }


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


def _matches_any(path: str, patterns: list[re.Pattern[str]]) -> bool:
    return any(p.search(path) for p in patterns)


def _tracked_files() -> list[str]:
    """All paths in the index (what would be committed)."""
    out = _run(["git", "ls-files"])
    return [ln for ln in out.splitlines() if ln]


def _staged_paths() -> list[str]:
    """Paths added/modified/deleted in the current commit."""
    out = _run(["git", "diff", "--cached", "--name-only"])
    return [ln for ln in out.splitlines() if ln]


def _hash_working_tree(path: str) -> str | None:
    """SHA-256 of the working-tree content for `path`, or None if missing."""
    full = REPO_ROOT / path
    try:
        return _hash_bytes(full.read_bytes())
    except FileNotFoundError:
        return None


def _hash_index(path: str) -> str | None:
    """SHA-256 of the index content for `path`, or None if not in the index."""
    try:
        data = _run_bytes(["git", "show", f":{path}"])
    except subprocess.CalledProcessError:
        return None
    return _hash_bytes(data)


def _collect_ibkr_hashes(
    paths: list[str],
    patterns: list[re.Pattern[str]],
    hash_fn: Callable[[str], str | None],
) -> dict[str, str]:
    """Build a {path: sha256} map for paths matching the trigger patterns.

    Paths that hash to None (missing) are skipped — only present files are
    recorded. Both receipt-write and gate-check use this with their respective
    `hash_fn` (working tree vs index).
    """
    out: dict[str, str] = {}
    for p in paths:
        if not _matches_any(p, patterns):
            continue
        h = hash_fn(p)
        if h is not None:
            out[p] = h
    return out


def _validate_receipt_structure(receipt: dict) -> str | None:
    """Return an error message if `receipt` is unusable, else None.

    Doesn't check freshness vs current state — only that the receipt has the
    fields cmd_check needs. Freshness is the hash-diff's job.
    """
    fh = receipt.get("file_hashes")
    if not isinstance(fh, dict) or not fh:
        return (
            f"receipt at {RECEIPT_PATH} is missing file_hashes.\n"
            "This is a pre-hash-gate receipt and is no longer accepted.\n"
            "Run scripts/tws-run.sh to regenerate."
        )
    sha = receipt.get("head_sha", "")
    if not _SHA_RE.match(sha):
        return f"receipt has invalid head_sha {sha!r}. Regenerate via scripts/tws-run.sh."
    expected = _list_tws_test_files()
    actual = set(receipt.get("test_files") or [])
    missing = expected - actual
    if missing:
        files = "\n".join(f"  - {f}" for f in sorted(missing))
        return (
            f"receipt at {sha[:8]} does not cover the full TWS suite. "
            f"Missing test files:\n{files}\n\nRun scripts/tws-run.sh to regenerate."
        )
    return None


def cmd_write(args: argparse.Namespace) -> int:
    xml_paths = [Path(p) for p in args.junit_xml]
    outcomes = _parse_junit(xml_paths)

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

    patterns = _load_trigger_patterns()
    file_hashes = _collect_ibkr_hashes(_tracked_files(), patterns, _hash_working_tree)
    if not file_hashes:
        sys.exit(
            "REFUSING to write TWS receipt: no IBKR-relevant files matched the\n"
            "trigger patterns. Check scripts/pre-commit/tws-trigger-paths.txt."
        )

    receipt = {
        "head_sha": _git_head(),
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "test_files": sorted(actual_files),
        "tests_passed": len(outcomes["passed"]),
        "command": args.command or "",
        "file_hashes": dict(sorted(file_hashes.items())),
    }
    RECEIPT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RECEIPT_PATH.write_text(json.dumps(receipt, indent=2) + "\n")
    print(
        f"TWS receipt written: {len(outcomes['passed'])} tests passed across "
        f"{len(actual_files)} files at {receipt['head_sha'][:8]} "
        f"({len(file_hashes)} IBKR-relevant files hashed)"
    )
    return 0


def cmd_check(_args: argparse.Namespace) -> int:
    patterns = _load_trigger_patterns()

    # Fast path: cmd_check runs on every commit. When nothing IBKR-relevant
    # is staged, the post-commit tree's IBKR content is byte-identical to the
    # current HEAD's — so the receipt's validity is unchanged by this commit
    # and there's no point hashing ~30 files. Bail out before the expensive
    # `git ls-files` + per-file `git show` work.
    staged_ibkr = [p for p in _staged_paths() if _matches_any(p, patterns)]
    if not staged_ibkr:
        return 0

    if not RECEIPT_PATH.exists():
        print(
            "TWS coverage gate: no receipt exists at .tws-run-receipts/last.json.\n"
            "\nStaged IBKR-relevant files:\n"
            + "\n".join(f"  - {p}" for p in sorted(staged_ibkr))
            + "\n\nRun:  scripts/tws-run.sh\nThen retry the commit."
        )
        return 1

    try:
        receipt = json.loads(RECEIPT_PATH.read_text())
    except json.JSONDecodeError as e:
        print(f"TWS coverage gate: receipt at {RECEIPT_PATH} is malformed ({e}).")
        print("Run scripts/tws-run.sh to regenerate.")
        return 1

    err = _validate_receipt_structure(receipt)
    if err:
        print(f"TWS coverage gate: {err}")
        return 1

    receipt_hashes: dict[str, str] = receipt["file_hashes"]
    receipt_sha: str = receipt["head_sha"]
    index_hashes = _collect_ibkr_hashes(_tracked_files(), patterns, _hash_index)

    index_paths = set(index_hashes)
    receipt_paths = set(receipt_hashes)
    changed = sorted(p for p in index_paths & receipt_paths if index_hashes[p] != receipt_hashes[p])
    added = sorted(index_paths - receipt_paths)
    removed = sorted(receipt_paths - index_paths)

    if not (changed or added or removed):
        return 0

    print(
        f"TWS coverage gate: IBKR-relevant content differs from the receipt at\n"
        f"{receipt_sha[:8]} ({receipt.get('ran_at', '?')}).\n"
    )
    if changed:
        print("Modified since receipt:")
        for p in changed:
            print(f"  - {p}")
            print(f"      receipt: {receipt_hashes[p][:12]}")
            print(f"      index:   {index_hashes[p][:12]}")
    if added:
        print("Added since receipt (no receipt coverage):")
        for p in added:
            print(f"  - {p}  ({index_hashes[p][:12]})")
    if removed:
        print("Removed since receipt (was covered, now missing):")
        for p in removed:
            print(f"  - {p}  (receipt: {receipt_hashes[p][:12]})")
    print(
        "\nRun scripts/tws-run.sh to regenerate the receipt against the current\n"
        "state, then retry the commit."
    )
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("write", help="parse junit xml and write receipt")
    w.add_argument(
        "--junit-xml",
        action="append",
        required=True,
        help="path to junit XML; pass multiple times for a rerun-merged receipt",
    )
    w.add_argument("--command", default="", help="record the pytest command for audit")
    w.set_defaults(func=cmd_write)
    c = sub.add_parser("check", help="pre-commit gate: verify receipt covers staged changes")
    c.set_defaults(func=cmd_check)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
