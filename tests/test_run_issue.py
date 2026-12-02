"""scripts/run-issue.sh (PT-96): a red run opens its workflow's issue, or comments on it.

`gh` is a fake on PATH: `gh issue list` prints the open issue's number (or nothing), every
call is recorded.
"""

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
TITLE = "Nightly app e2e is red"
RUN = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "easypeasyops/platform",
    "GITHUB_RUN_ID": "123",
    "GITHUB_SHA": "abc123",
}


def _run_issue(tmp_path: Path, *args: str, open_issue: str = "") -> tuple[int, list[str]]:
    calls = tmp_path / "calls"
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        f'if [[ "$1 $2" == "issue list" ]]; then printf %s "{open_issue}"; fi\n'
    )
    gh.chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/run-issue.sh", *args],
        env={**os.environ, **RUN, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    return run.returncode, calls.read_text().splitlines() if calls.exists() else []


def test_a_red_run_opens_the_issue(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "red", TITLE)
    assert code == 0
    assert calls[-1].startswith(f"issue create --title {TITLE} --body ")
    assert "[run](https://github.com/easypeasyops/platform/actions/runs/123)" in calls[-1]
    assert "failed on abc123." in calls[-1]


def test_a_red_run_comments_on_the_open_issue_rather_than_opening_another(
    tmp_path: Path,
) -> None:
    code, calls = _run_issue(tmp_path, "red", TITLE, open_issue="7")
    assert code == 0
    assert calls[-1].startswith("issue comment 7 --body ")
    assert not any(c.startswith("issue create") for c in calls)


def test_anything_else_is_refused(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "purple", TITLE)
    assert code == 2
    assert calls == []


def test_the_nightly_reports_through_it() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/nightly-app-e2e.yml").read_text())
    steps = workflow["jobs"]["report"]["steps"]
    assert steps[-1]["run"] == f'scripts/run-issue.sh red "{TITLE}"'
