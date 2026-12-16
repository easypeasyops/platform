#!/usr/bin/env python3
"""PreToolUse hook of the platform-test-writer agent (its frontmatter): it may edit only
tests/** and tools/<tool>/tests/**, and run only `uv run pytest -n 0 ...` or, for a tool's
own tests (no xdist there), `uv run --directory tools/<tool> pytest ...`, never
Docker-backed tests, plus ruff and mypy on test files (repo-relative or absolute paths).
Reads the hook's JSON on stdin and prints a deny decision, or nothing to let the call through.
tests/test_test_writer_guard.py covers it."""

import json
import re
import sys
from pathlib import Path
from typing import Any

EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PYTEST = re.compile(r"uv run (pytest -n 0|--directory tools/[a-z0-9-]+ pytest) [^;&|<>`$()\n]+")
TESTS = re.compile(r"(tools/[a-z0-9-]+/)?tests/")
TEST_PATH = re.compile(r"(tools/[a-z0-9-]+/)?tests/[\w./-]+")
LINT = re.compile(r"uv run (ruff check( --fix)?|ruff format( --check)?|mypy)((?: [\w./-]+)+)")


def _repo_relative(file_path: str) -> str | None:
    path = Path(file_path).resolve()
    for parent in path.parents:
        if (parent / ".git").exists():
            return path.relative_to(parent).as_posix()
    return None


def _test_file(arg: str) -> bool:
    """A test file named from the repo root, or by its absolute path in a checkout."""
    rel = _repo_relative(arg) if arg.startswith("/") else arg
    return rel is not None and TEST_PATH.fullmatch(rel) is not None


def check(payload: dict[str, Any]) -> str | None:
    """Why the call is refused, or None to let it through."""
    tool_input = payload.get("tool_input") or {}
    if payload.get("tool_name") == "Bash":
        command = tool_input.get("command", "").strip()
        lint = LINT.fullmatch(command)
        if lint and ".." not in command and all(map(_test_file, lint[4].split())):
            return None
        if not PYTEST.fullmatch(command):
            return (
                "platform-test-writer runs only `uv run pytest -n 0 <test files>`, "
                "`uv run --directory tools/<tool> pytest <test files>`, and "
                "`uv run ruff check|format` or `uv run mypy` on its test files."
            )
        if "not integration" not in command:
            return 'Add -m "not integration": integration tests start Docker.'
        return None
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if payload.get("tool_name") in EDITS and path is not None:
        rel = _repo_relative(path)
        if rel is None or not TESTS.match(rel):
            return f"platform-test-writer edits only tests/**, tools/<tool>/tests/**; not {path}."
    return None


def main() -> int:
    reason = check(json.load(sys.stdin))
    if reason:
        decision = {"permissionDecision": "deny", "permissionDecisionReason": reason}
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
