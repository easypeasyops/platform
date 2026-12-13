"""scripts/oncall/gh-issue-guard.py (PT-231): an on-call run's `gh issue` command reaches only
the app's repo the check set for the run."""

import importlib.util
import json
import os
import subprocess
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
    ],
)
def test_refused(command: str) -> None:
    assert guard.refusal(command, REPO), command


def test_no_repo_for_the_run_refuses_every_gh_issue() -> None:
    assert guard.refusal(f"gh issue list --repo {REPO}", "")


def test_the_hook_exits_2_with_the_reason_and_0_otherwise() -> None:
    def run(command: str) -> subprocess.CompletedProcess[str]:
        event = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
        return subprocess.run([str(GUARD)], input=event, capture_output=True, text=True,
                              env=os.environ | {"ONCALL_APP_REPO": REPO})  # fmt: skip

    refused = run(f"gh issue comment --repo {REPO} 3 --repo easypeasyops/platform")
    assert refused.returncode == 2
    assert "exactly one --repo/-R" in refused.stderr
    assert run(f"gh issue comment --repo {REPO} 3 --body b").returncode == 0
