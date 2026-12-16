"""The platform-test-writer agent's hook: it edits only tests/** and runs only Docker-free
pytest."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / ".claude/agents/platform/test-writer-guard.py"
spec = importlib.util.spec_from_file_location("test_writer_guard", GUARD)
assert spec
assert spec.loader
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

PYTEST = 'uv run pytest -n 0 -m "not integration" tests/test_platform.py'
TOOL_PYTEST = 'uv run --directory tools/servicemonitor pytest -m "not integration" tests/x.py'


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Edit", {"file_path": str(ROOT / "tests/test_platform.py")}),
        ("Write", {"file_path": str(ROOT / "tests/new_dir/test_new.py")}),
        ("Read", {"file_path": str(ROOT / "scripts/cluster.sh")}),
        ("Bash", {"command": PYTEST}),
        ("Edit", {"file_path": str(ROOT / "tools/servicemonitor/tests/test_problems.py")}),
        ("Bash", {"command": TOOL_PYTEST}),
        ("Bash", {"command": "uv run ruff check --fix tests/test_platform.py"}),
        ("Bash", {"command": "uv run ruff format tests/test_platform.py tests/test_x.py"}),
        ("Bash", {"command": "uv run mypy tools/servicemonitor/tests/test_problems.py"}),
        # A worktree's agent names its files by absolute path (PT-293).
        ("Bash", {"command": f"uv run ruff check --fix {ROOT}/tests/test_platform.py"}),
        ("Bash", {"command": f"uv run mypy {ROOT}/tests/a.py tests/b.py"}),
    ],
)
def test_allowed(tool: str, tool_input: dict[str, Any]) -> None:
    assert guard.check({"tool_name": tool, "tool_input": tool_input}) is None


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Edit", {"file_path": str(ROOT / "scripts/cluster.sh")}),
        ("Write", {"file_path": str(ROOT / "tests/../CLAUDE.md")}),
        ("NotebookEdit", {"notebook_path": str(ROOT / "docs/x.ipynb")}),
        ("Bash", {"command": "uv run pytest -n 0 tests/test_platform.py"}),
        ("Bash", {"command": "uv run pytest tests/test_platform.py"}),
        ("Bash", {"command": PYTEST + " && rm -rf deploy"}),
        ("Bash", {"command": PYTEST + " $(kubectl delete ns x)"}),
        ("Bash", {"command": "echo x > scripts/cluster.sh"}),
        ("Edit", {"file_path": str(ROOT / "tools/servicemonitor/app.py")}),
        ("Bash", {"command": "uv run --directory tools/servicemonitor pytest tests/x.py"}),
        ("Bash", {"command": TOOL_PYTEST.replace("tools/servicemonitor", "tools/../x")}),
        ("Bash", {"command": TOOL_PYTEST.replace("tools/servicemonitor", "/etc")}),
        ("Bash", {"command": "uv run ruff format scripts/cluster.sh"}),
        ("Bash", {"command": "uv run ruff check --fix tests/../scripts/x.py"}),
        ("Bash", {"command": "uv run ruff check --config x.toml tests/test_platform.py"}),
        ("Bash", {"command": "uv run mypy tests/test_platform.py && rm -rf deploy"}),
        ("Bash", {"command": f"uv run ruff check --fix {ROOT}/scripts/x.py"}),
        ("Bash", {"command": f"uv run ruff format {ROOT}/tests/../scripts/x.py"}),
        ("Bash", {"command": "uv run ruff check --fix /tmp/tests/x.py"}),
    ],
)
def test_refused(tool: str, tool_input: dict[str, Any]) -> None:
    assert guard.check({"tool_name": tool, "tool_input": tool_input})


def test_the_hook_prints_a_deny() -> None:
    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "CLAUDE.md")}}
    out = subprocess.run(
        [sys.executable, str(GUARD)], input=json.dumps(payload), capture_output=True, text=True
    )
    assert json.loads(out.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
