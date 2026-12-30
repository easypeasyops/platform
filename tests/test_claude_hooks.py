""".claude/hooks/guard.py, the Claude Code hooks in .claude/settings.json: what each of
CLAUDE.md's "never" rules refuses or asks about, and what it lets through."""

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / ".claude/hooks/guard.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guard", GUARD)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def decision(tool: str, tool_input: dict[str, Any]) -> str | None:
    answer = guard.pre({"tool_name": tool, "tool_input": tool_input}, ROOT)
    return answer["hookSpecificOutput"]["permissionDecision"] if answer else None


@pytest.mark.parametrize(
    "command",
    [
        "kubectl --context kind-shortly delete pod x",
        "kubectl apply -f deploy/x.yaml",
        "kubectl -n links scale deploy/web --replicas=0",
        "kubectl rollout restart deploy/web",
        "kubectl -n links exec -it web-0 -- sh",
        "cd deploy && KUBECONFIG=k /usr/local/bin/kubectl patch cm x -p '{}'",
        "kubectl get pods | xargs echo && kubectl edit cm x",
        "helm upgrade platform charts/platform",
        "git push --force origin main",
        "git push origin +main",
    ],
)
def test_changing_the_cluster_or_mains_history_is_refused(command: str) -> None:
    assert decision("Bash", {"command": command}) == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "git push origin service/v1.8.0",
        "git push origin refs/tags/servicemonitor/v0.4.0",
        "git push --tags",
        "git push origin main",
        "scripts/cluster.sh up",
        "bash scripts/cluster.sh down",
        "scripts/release-servicemonitor.sh 0.22.1 notes.md",
        "bash scripts/release-servicemonitor.sh 0.22.1 notes.md --after 1213",
        "kind delete cluster --name shortly",
    ],
)
def test_tags_direct_pushes_and_the_live_cluster_need_emrah(command: str) -> None:
    assert decision("Bash", {"command": command}) == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "kubectl --context kind-shortly get pods -A",
        "kubectl -n links logs deploy/web --tail=50",
        "kubectl top node",
        "kubectl describe pod x -l app=delete",
        "kubectl apply --dry-run=server -f x.yaml",
        "kubectl diff -f x.yaml",
        "helm template charts/service",
        "git push -u origin claude/project-redesign",
        "git push --force-with-lease origin claude/project-redesign",
        "echo 'kubectl delete is refused'",
        "uv run pytest -n 0 tests/test_claude_hooks.py",
    ],
)
def test_reading_and_ordinary_work_pass(command: str) -> None:
    assert decision("Bash", {"command": command}) is None


def test_the_vendored_metrics_server_is_never_edited() -> None:
    path = ROOT / "deploy/platform/metrics-server/components.yaml"
    assert decision("Edit", {"file_path": str(path)}) == "deny"


def test_a_prod_values_edit_needs_emrah() -> None:
    assert decision("Write", {"file_path": str(ROOT / "apps/links/envs/prod.yaml")}) == "ask"
    assert decision("Write", {"file_path": str(ROOT / "apps/links/envs/staging.yaml")}) is None


def test_an_edit_in_another_worktree_is_guarded_too(tmp_path: Path) -> None:
    """Tickets are worked in worktrees beside the session's own checkout; another repo's files
    aren't this guard's."""

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path / "main"), *args], check=True)

    def ask(file_path: Path) -> str:
        payload = {
            "cwd": str(tmp_path / "main"),
            "tool_name": "Write",
            "tool_input": {"file_path": str(file_path)},
        }
        return subprocess.run(
            [sys.executable, GUARD, "pre"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    for repo in ("main", "other"):
        subprocess.run(["git", "init", "-q", str(tmp_path / repo)], check=True)
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    git(*identity, "commit", "-q", "--allow-empty", "-m", "x")
    git("worktree", "add", "-q", str(tmp_path / "wt"))
    prod = "apps/new/envs/prod.yaml"  # its folders don't exist yet
    assert '"ask"' in ask(tmp_path / "main" / prod)
    assert '"ask"' in ask(tmp_path / "wt" / prod)
    assert ask(tmp_path / "other" / prod) == ""


def context(file_path: str) -> str:
    answer = guard.post({"tool_input": {"file_path": str(ROOT / file_path)}}, ROOT, lint=False)
    return str(answer["hookSpecificOutput"]["additionalContext"]) if answer else ""


def test_an_edit_names_what_changes_with_it() -> None:
    assert "verify-image.sh" in context("deploy/policies/allowed-images.yaml")
    assert "chart-golden.sh" in context("charts/service/templates/deployment.yaml")
    assert "gen_skill_catalog.py" in context(".claude/skills/platform-release/SKILL.md")
    assert context("README.md") == ""


@pytest.mark.parametrize(
    ("rel", "folder", "typed"),
    [
        ("tests/test_x.py", ".", True),
        ("scripts/x.py", ".", False),  # its dependencies are its own (uv run --script)
        ("tools/servicemonitor/app/pages.py", "tools/servicemonitor", True),
        ("tools/servicemonitor/tests/test_x.py", "tools/servicemonitor", True),
        ("tools/servicemonitor/scripts/x.py", "tools/servicemonitor", False),
    ],
)
def test_an_edited_python_file_gets_its_own_projects_checks(
    rel: str, folder: str, typed: bool
) -> None:
    checks = guard._checks(rel, ROOT)
    assert {cwd for _, cwd in checks} == {ROOT / folder}
    names = [" ".join(cmd) for cmd, _ in checks]
    assert any("ruff check" in name for name in names)
    assert any("ruff format --check" in name for name in names)
    assert any("mypy" in name for name in names) is typed


def test_a_failing_check_is_reported_and_a_passing_one_is_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def python(code: str) -> tuple[list[str], Path]:
        return [sys.executable, "-c", code], ROOT

    found = python("print('x.py:1: error: bad type'); raise SystemExit(1)")
    monkeypatch.setattr(guard, "_checks", lambda rel, root: [python("print('fine')"), found])
    report = guard._lint("tests/test_x.py", ROOT)
    assert "bad type" in report
    assert "fine" not in report
    monkeypatch.setattr(guard, "_checks", lambda rel, root: [python("print('fine')")])
    assert guard._lint("tests/test_x.py", ROOT) is None


def test_the_hook_answers_on_stdout_as_claude_code_runs_it() -> None:
    payload = {
        "cwd": str(ROOT),
        "tool_name": "Bash",
        "tool_input": {"command": "kubectl delete ns x"},
    }
    done = subprocess.run(
        [sys.executable, GUARD, "pre"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_guard_runs_on_the_laptops_python3() -> None:
    """The hook runs as `python3`, 3.13 on the laptop: ruff formats for 3.14 (py314), whose
    unparenthesised `except A, B:` is a SyntaxError there."""
    ast.parse(GUARD.read_text(), feature_version=(3, 13))


def test_settings_wire_the_guard_for_both_events() -> None:
    hooks = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]
    assert 'guard.py" pre' in hooks["PreToolUse"][0]["hooks"][0]["command"]
    assert 'guard.py" post' in hooks["PostToolUse"][0]["hooks"][0]["command"]


def reason(tool: str, tool_input: dict[str, Any]) -> str:
    answer = guard.pre({"tool_name": tool, "tool_input": tool_input}, ROOT)
    return str(answer["hookSpecificOutput"]["permissionDecisionReason"]) if answer else ""


def test_the_owner_in_its_messages_comes_from_platform_yaml(tmp_path: Path) -> None:
    """PT-277: an adopter's platform.yaml names their owner; a checkout without it says "the
    owner"."""
    owner = yaml.safe_load((ROOT / "platform.yaml").read_text())["owner"]["name"]
    assert owner == guard.OWNER
    assert f"{owner}'s go-ahead" in reason("Bash", {"command": "git push --tags"})
    assert f"{owner}'s to merge" in reason(
        "Edit", {"file_path": str(ROOT / "apps/a/envs/prod.yaml")}
    )
    assert f"{owner}'s yes" in reason("Bash", {"command": "kubectl delete pod x"})
    fake = tmp_path / "platform.yaml"
    fake.write_text("atlassian:\n  project: X\nowner:\n  github: ada\n  name: Ada\n")
    assert guard._owner_name(fake) == "Ada"
    assert guard._owner_name(tmp_path / "missing.yaml") == "the owner"
