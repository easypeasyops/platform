"""scripts/oncall/gh-issue-guard.py (PT-231): an on-call run's `gh issue` command reaches only
the app's repo the check set for the run."""

import importlib.util
import json
import os
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "scripts/oncall/gh-issue-guard.py"
_spec = importlib.util.spec_from_file_location("gh_issue_guard", GUARD)
assert _spec
assert _spec.loader
guard = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard)

REPO = "easypeasyops/oncall-drill"
PLATFORM_URL = "https://github.com/easypeasyops/platform"
PLATFORM_PR = (
    "gh pr create --repo easypeasyops/platform --base main --head oncall/pt-301-x"
    " --title 'oncall: PT-301: x' --body 'reverts y, see issue 3 and run curl -s z'"
)


@pytest.fixture(autouse=True)
def platform_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check sets the platform's repo from platform.yaml for each run (PT-279)."""
    monkeypatch.setenv("ONCALL_PLATFORM_REPO", "easypeasyops/platform")


@pytest.mark.parametrize(
    "command",
    [
        f"gh issue create --repo {REPO} --title 'x in oncall-drill-staging: y' --body 'a | b > c'",
        f'gh issue comment --repo {REPO} 3 --body "kubectl get pods; then $HOME"',
        f"gh issue comment --repo {REPO} 3 --body 'see `kubectl get pods` $(x)'",
        f"gh issue list -R {REPO} --state all --search 'x' --json url",
        f"gh issue view --repo={REPO} 3",
        f"gh issue reopen -R={REPO} 3",
        "kubectl get pods -n oncall-drill-staging",
        "kubectl get pods | head",
        "curl -s 'http://prometheus.localhost:8090/api/v1/query?query=ALERTS%7Ba%3D%22b%22%7D'",
        "curl -s http://servicemonitor.localhost:8090/api/problems",
        f"gh issue comment --repo {REPO} 3 --body 'run curl -s x -o y to see it'",
        f"gh issue comment --repo {REPO} 3 --body 'see git log --output=x'",
        "git log --oneline -5",
        "git show abc123 --stat",
        "git log --grep 'curl' --oneline",
        "git log -S 'gh pr' -- scripts/",
        f"gh pr list --repo {REPO} --state merged --limit 10 --json number,title,mergedAt,url",
        f"gh pr view --repo {REPO} 12 --json files",
        f"gh pr view -R {REPO} 12",
        f"gh issue comment --repo {REPO} 3 --body 'caused by {PLATFORM_URL}/pull/801'",
        f"gh issue list --repo {REPO} --search 'ArgoCDAppUnhealthy in oncall-drill-staging'",
        f"gh issue comment --repo {REPO} 3 --body 'a {{b}} $x'",
        PLATFORM_PR.replace("see issue 3", f"see {PLATFORM_URL}/pull/801"),
    ],
)
def test_allowed(command: str) -> None:
    assert guard.refusal(command, REPO) is None


@pytest.mark.parametrize(
    "command",
    [
        f"gh issue comment --repo {REPO} 3 --body b --repo easypeasyops/platform",
        f"gh issue comment --repo {REPO} 3 -R easypeasyops/platform",
        f"gh issue comment --repo {REPO} 3 -Reasypeasyops/platform",
        f"gh issue comment --repo {REPO} 3 --repo={REPO}",
        "gh issue create --repo easypeasyops/platform --title x",
        "gh issue create -R easypeasyops/links --title x",
        "gh issue create --title x",
        f"gh issue create --repo {REPO} --title x; gh pr create",
        f"gh issue create --repo {REPO} --title x && rm -rf .",
        f"gh issue list --repo {REPO} | tee out",
        f"gh issue view --repo {REPO} 3 > out",
        f"gh issue create --repo {REPO} --title x --body $(cat ~/.ssh/id)",
        f'gh issue create --repo {REPO} --title x --body "`id`"',
        f"gh issue create --repo {REPO} --title x\ngh pr create",
        f"GH_REPO=easypeasyops/platform gh issue create --repo {REPO} --title x",
        f"/opt/homebrew/bin/gh issue create --repo {REPO} --title x",
        "curl -s http://prometheus.localhost:8090/api/v1/x -o apps/shortly/envs/prod.yaml",
        "curl -s 'http://prometheus.localhost:8090/api/v1/x' -X POST -d @/etc/hosts",
        "curl -s 'http://prometheus.localhost:8090/api/v1/x' > apps/shortly/envs/prod.yaml",
        "curl -s -o out http://servicemonitor.localhost:8090/api/problems",
        "kubectl get pods; curl -s http://prometheus.localhost:8090/api/v1/x -o f",
        "curl -sO http://prometheus.localhost:8090/api/v1/x",
        "git log --output=/tmp/x",
        "git log --output=apps/shortly/envs/prod.yaml",
        "git log --output f",
        "git log --outp=x",
        "git log --ou=f",
        "git show --output=f HEAD",
        "git show HEAD:apps/shortly/envs/prod.yaml > x",
        "git log | sh",
        "git log --oneline; rm x",
        "git log && rm x",
        "kubectl get pods; git log --output=x",
        "git log $(rm x)",
        "git log `rm x`",
        "git show ${HOME}",
        "git log\nrm x",
        "git log < x",
        f"gh pr merge --repo {REPO} 3",
        f"gh pr edit --repo {REPO} 3 --body b",
        f"gh pr list --repo {REPO} --repo easypeasyops/platform",
        f"gh pr list --repo easypeasyops/platform --repo {REPO}",
        "gh pr list --repo easypeasyops/platform",
        "gh pr view --repo easypeasyops/links 12",
        "gh pr list --state merged",
        f"gh pr list --repo {REPO} | tee out",
        "git log $'--output=apps/shortly/envs/prod.yaml'",
        "git log {--output=/tmp/x,--oneline}",
        f"gh pr view --repo {REPO} 12 {{--repo,easypeasyops/platform}}",
        f"gh issue comment --repo {REPO} 3 $'--repo' easypeasyops/platform --body b",
        f"gh pr list --repo {REPO} --state $x",
        f"gh pr view --repo {REPO} {PLATFORM_URL}/pull/1",
        f"gh issue comment --repo {REPO} {PLATFORM_URL}/issues/5 --body b",
        f"gh issue view --repo {REPO} easypeasyops/platform#5",
        f"gh pr view --repo {REPO} http://github.com/easypeasyops/links/pull/2",
        f"gh pr view --repo {REPO} github.com/easypeasyops/links/pull/2",
        f"gh pr list --repo {REPO} --search 'repo:easypeasyops/platform'",
        f"gh issue list --repo {REPO} --search 'x org:easypeasyops'",
        f"gh pr list --repo {REPO} -S 'user:emrah'",
        f"gh issue list --repo {REPO} --search 'owner:easypeasyops'",
        f"gh pr view --repo {REPO} 12 > out",
        f"gh pr list --repo {REPO}; rm x",
        f"gh pr view --repo {REPO} 12 --json $(id)",
        f"gh pr create --repo {REPO} --base main --head x",
        f"{PLATFORM_PR} --repo easypeasyops/platform",
        "gh pr create --repo easypeasyops/links --base main --head x --title t --body b",
        "gh pr create --base main --head x --title t --body b",
        f"{PLATFORM_PR}; rm x",
    ]
    + [
        f"gh pr {verb} --repo {REPO} 3"
        for verb in ("merge", "edit", "close", "comment", "checkout", "review", "ready", "reopen")
    ],
)
def test_refused(command: str) -> None:
    assert guard.refusal(command, REPO), command


@pytest.mark.parametrize("repo", ["", REPO])
def test_the_alone_runs_pr_is_the_guards_to_allow_whether_or_not_the_run_has_a_repo(
    repo: str,
) -> None:
    assert guard.refusal(PLATFORM_PR, repo) is None  # the permission rules decide who has it


def test_without_the_platform_repo_the_alone_runs_pr_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONCALL_PLATFORM_REPO")
    assert guard.refusal(PLATFORM_PR, REPO)


def test_no_repo_for_the_run_refuses_every_gh_issue() -> None:
    assert guard.refusal(f"gh issue list --repo {REPO}", "")


@pytest.mark.parametrize(
    "command",
    [
        f"gh pr list --repo {REPO} --state merged",
        f"gh pr view --repo {REPO} 12",
        "gh pr list --repo easypeasyops/platform",
        "gh pr create --repo easypeasyops/links --base main --head x --title t --body b",
        f"{PLATFORM_PR} --repo easypeasyops/platform",
    ],
)
def test_no_repo_for_the_run_refuses_every_gh_pr_read_and_other_pr(command: str) -> None:
    assert guard.refusal(command, ""), command


def test_git_log_output_is_refused_though_the_base_rule_matches_it() -> None:
    """`Bash(git log *)` matches `git log --output=<file>`, which writes a file: the guard is
    what stops it (PT-242)."""
    command = "git log --output=apps/shortly/envs/prod.yaml"
    assert fnmatchcase(command, "git log *")
    assert guard.refusal(command, REPO)
    assert guard.refusal(command, "")


@pytest.mark.parametrize("repo", ["", REPO])
def test_git_log_and_show_are_for_every_run(repo: str) -> None:
    assert guard.refusal("git log --oneline -5", repo) is None
    assert guard.refusal("git show abc123 --stat", repo) is None
    assert guard.refusal("git log --output=x", repo)


def test_the_hook_exits_2_with_the_reason_and_0_otherwise() -> None:
    def run(command: str) -> subprocess.CompletedProcess[str]:
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return subprocess.run([str(GUARD)], input=event, capture_output=True, text=True,
                              env=os.environ | {"ONCALL_APP_REPO": REPO})  # fmt: skip

    refused = run(f"gh issue comment --repo {REPO} 3 --repo easypeasyops/platform")
    assert refused.returncode == 2
    assert "exactly one --repo/-R" in refused.stderr
    assert run(f"gh issue comment --repo {REPO} 3 --body b").returncode == 0


HIDDEN = '"x\\\\"; touch /tmp/x; echo "y"'  # bash: "x\\" ends the quote, so `touch` runs


@pytest.mark.parametrize(
    "command",
    [
        f"gh issue view 1 --repo {REPO} {HIDDEN}",
        f"gh pr view 1 --repo {REPO} {HIDDEN}",
        f"git log {HIDDEN}",
        f"curl -s {HIDDEN}",
        f'gh issue comment --repo {REPO} 3 --body "a\\\\\\\\"; rm x; echo "b"',
        f'gh issue view --repo {REPO} 3 \\"; touch /tmp/x; echo \\"',
        'git log \\"; rm x; echo \\"',
        "git log \\\n--output=x",
        f"gh issue view 1 --repo {REPO} \\\n--repo easypeasyops/platform",
        'git log "--out\\\nput=x"',
    ],
)
def test_a_backslash_before_a_quote_hides_no_second_command(command: str) -> None:
    """An even backslash run before `"` is a real closing quote, and `\\"` outside quotes
    opens none, and a backslash before a newline (bash joins the lines) is refused (PT-322)."""
    assert guard.refusal(command, REPO), command


@pytest.mark.parametrize(
    "command",
    [
        f'gh issue comment --repo {REPO} 3 --body "say \\"hi\\" then a; b"',
        f'gh issue comment --repo {REPO} 3 --body "a\\\\\\"; b"',
        f'gh issue comment --repo {REPO} 3 --body "C:\\\\dir | x"',
    ],
)
def test_an_escaped_quote_inside_quotes_keeps_the_string_open(command: str) -> None:
    """An odd backslash run before `"` escapes it, so what follows is still quoted (PT-322)."""
    assert guard.refusal(command, REPO) is None
