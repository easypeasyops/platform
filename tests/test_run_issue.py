"""scripts/run-issue.sh (PT-96, PT-140, PT-173): a red run opens its workflow's issue, or
comments on it, naming the first red step and any detail; a green run closes it.

`gh` is a fake on PATH: `gh issue list` prints the open issue's number (or nothing), `gh api`
the run's jobs (or fails), every call is recorded.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
TITLE = "Nightly app e2e is red"
RUN = {
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "easypeasyops/platform",
    "GITHUB_RUN_ID": "123",
    "GITHUB_RUN_ATTEMPT": "2",
    "GITHUB_SHA": "abc123",
}
JOBS: dict[str, Any] = {
    "jobs": [
        {"name": "matrix", "conclusion": "success", "steps": []},
        {
            "name": "GKE e2e",
            "conclusion": "failure",
            "steps": [
                {"name": "Init", "conclusion": "success"},
                {"name": "Create the cluster", "conclusion": "failure"},
                {"name": "Nothing left in GCP", "conclusion": "failure"},
            ],
        },
    ]
}


def _run_issue(
    tmp_path: Path,
    *args: str,
    open_issue: str = "",
    jobs: dict[str, Any] | None = JOBS,
    context: dict[str, str] = RUN,
) -> tuple[int, list[str]]:
    """`jobs` None: the run's jobs can't be read. `context` {}: called from the laptop."""
    calls = tmp_path / "calls"
    (tmp_path / "jobs.json").write_text(json.dumps(jobs))
    api = f'jq -r "${{@: -1}}" {tmp_path}/jobs.json' if jobs else "exit 1"
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >>{calls}\n'
        f'if [[ "$1 $2" == "issue list" ]]; then printf %s "{open_issue}"; fi\n'
        f'if [[ "$1" == api ]]; then {api}; fi\n'
    )
    gh.chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/run-issue.sh", *args],
        env={
            **{k: v for k, v in os.environ.items() if k not in RUN},
            **context,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
        },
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
    assert "(run ID 123) failed on abc123." in calls[-1]
    assert "First red step: GKE e2e / Create the cluster." in calls[-1]
    assert "api repos/easypeasyops/platform/actions/runs/123/attempts/2/jobs --jq " in calls[1]


def test_a_red_run_adds_its_detail(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "red", TITLE, "The GCP foundation drifted from main:")
    assert code == 0
    # The fake records one line per call: the body's lines follow its first.
    assert "\n".join(calls[-3:]).endswith(
        "Create the cluster.\n\nThe GCP foundation drifted from main:"
    )


def test_a_run_whose_jobs_cant_be_read_is_still_reported(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "red", TITLE, jobs=None)
    assert code == 0
    assert calls[-1].startswith(f"issue create --title {TITLE} ")
    assert "First red step: none found, see the run." in calls[-1]


def test_a_red_run_comments_on_the_open_issue_rather_than_opening_another(
    tmp_path: Path,
) -> None:
    code, calls = _run_issue(tmp_path, "red", TITLE, open_issue="7")
    assert code == 0
    assert calls[-1].startswith("issue comment 7 --body ")
    assert not any(c.startswith("issue create") for c in calls)


def test_a_green_run_closes_the_open_issue(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "green", TITLE, open_issue="7")
    assert code == 0
    assert calls[-1].startswith("issue close 7 --comment ")
    assert "(run ID 123) passed on abc123: closing." in calls[-1]


def test_a_found_run_files_its_report_without_calling_it_a_failure(tmp_path: Path) -> None:
    """PT-260: drift is the weekly wiki check's finding, not a failure: no red step looked up."""
    for open_issue, call in (
        ("", f"issue create --title {TITLE} --body "),
        ("7", "issue comment 7 --body "),
    ):
        code, calls = _run_issue(tmp_path, "found", TITLE, "2 pages changed", open_issue=open_issue)
        assert code == 0
        body = "\n".join(calls[-3:])
        assert body.startswith(call)
        assert "(run ID 123) found, on abc123:\n\n2 pages changed" in body
        assert "failed" not in body
        assert not any(c.startswith("api ") for c in calls)
        (tmp_path / "calls").unlink()


def test_a_found_run_from_the_laptop_says_found(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "found", TITLE, "2 pages changed", context={})
    assert code == 0
    assert calls[-1].startswith(f"issue create --title {TITLE} --body ")
    assert calls[-1].endswith("found. 2 pages changed")


def test_a_green_run_with_no_open_issue_does_nothing(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "green", TITLE)
    assert code == 0
    assert len(calls) == 1
    assert calls[0].startswith("issue list ")


def test_from_the_laptop_a_red_run_opens_the_issue_with_its_detail(tmp_path: Path) -> None:
    """PT-232's drill runs on the laptop: no workflow run to link or read."""
    code, calls = _run_issue(tmp_path, "red", TITLE, "canary drill: no ticket", context={})
    assert code == 0
    assert calls[-1].startswith(f"issue create --title {TITLE} --body ")
    assert calls[-1].endswith("failed. canary drill: no ticket")
    assert not any(c.startswith("api ") for c in calls)


def test_from_the_laptop_red_comments_and_green_closes(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "red", TITLE, "again", open_issue="7", context={})
    assert code == 0
    assert calls[-1].startswith("issue comment 7 --body ")
    code, calls = _run_issue(tmp_path, "green", TITLE, "refused drill", open_issue="7", context={})
    assert code == 0
    assert calls[-1].startswith("issue close 7 --comment ")
    assert calls[-1].endswith("passed: refused drill. Closing.")


def test_anything_else_is_refused(tmp_path: Path) -> None:
    code, calls = _run_issue(tmp_path, "purple", TITLE)
    assert code == 2
    assert calls == []


def _report(workflow: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    report: dict[str, Any] = loaded["jobs"]["report"]
    assert report["permissions"] == {"contents": "read", "actions": "read", "issues": "write"}
    return report


def test_the_nightly_reports_red_and_green() -> None:
    """A scheduled night, red if any job failed, green once its e2e, its restore drill and
    its new app passed (PT-180, PT-170, PT-209); a cancelled night reports nothing."""
    report = _report("nightly-app-e2e.yml")
    assert report["needs"] == ["matrix", "e2e", "restore-drill", "new-app"]
    assert "github.event_name == 'schedule'" in report["if"]
    condition = " ".join(report["if"].split())
    assert "contains(needs.*.result, 'failure')" in condition
    assert (
        "|| (needs.e2e.result == 'success' && needs.restore-drill.result == 'success'"
        " && needs.new-app.result == 'success')" in condition
    )
    step = report["steps"][-1]
    assert step["env"]["COLOUR"] == "${{ contains(needs.*.result, 'failure') && 'red' || 'green' }}"
    assert step["run"] == f'scripts/run-issue.sh "$COLOUR" "{TITLE}"'


@pytest.mark.parametrize(
    ("workflow", "job", "title"),
    [
        ("gke-e2e.yml", "gke", "GKE e2e is red"),
        ("gke-reaper.yml", "reap", "GKE reaper is red"),
        ("eks-e2e.yml", "eks", "EKS e2e is red"),
        ("eks-reaper.yml", "reap", "EKS reaper is red"),
        ("onboarding-e2e.yml", "onboard", "Onboarding e2e is red"),
        ("ztest-reaper.yml", "reap", "ztest reaper is red"),
        ("adopter-e2e.yml", "adopt", "Adopter e2e is red"),
    ],
)
def test_the_gke_run_and_reaper_report_red_and_green(workflow: str, job: str, title: str) -> None:
    """After the job, red or green; a cancelled or skipped (dormant) job reports nothing."""
    report = _report(workflow)
    assert report["needs"] == job
    assert f"needs.{job}.result == 'failure' || needs.{job}.result == 'success'" in report["if"]
    step = report["steps"][-1]
    colour = f"needs.{job}.result == 'success' && 'green' || 'red'"
    assert step["env"]["COLOUR"] == f"${{{{ {colour} }}}}"
    assert step["run"] == f'scripts/run-issue.sh "$COLOUR" "{title}"'


def test_the_wiki_drift_check_reports_what_it_found_and_keeps_its_credentials_secret() -> None:
    """PT-222: drift or a failed check files the report, a clean run closes it; a cancelled
    check reports nothing. PT-260: drift (exit 1) is found and the run green; only a check
    that broke is red. The Confluence credentials come from secrets only."""
    report = _report("wiki-drift.yml")
    assert report["needs"] == "check"
    assert "needs.check.result == 'failure' || needs.check.result == 'success'" in report["if"]
    step = report["steps"][-1]
    assert step["env"]["COLOUR"] == (
        "${{ needs.check.result == 'failure' && 'red'"
        " || needs.check.outputs.found == 'true' && 'found' || 'green' }}"
    )
    assert step["env"]["REPORT"] == "${{ needs.check.outputs.report }}"
    run = " ".join(step["run"].replace("\\\n", " ").split())
    assert run.startswith('scripts/run-issue.sh "$COLOUR" "PLAT pages drifted from the repo" ')
    fallback = "No report: the check could not run. Its log names the refused request."
    assert run.endswith(f'"${{REPORT:-{fallback}}}"')
    workflow = yaml.safe_load((ROOT / ".github/workflows/wiki-drift.yml").read_text())
    assert workflow["permissions"] == {"contents": "read"}
    check = next(s for s in workflow["jobs"]["check"]["steps"] if s.get("id") == "check")
    assert 'if ((status == 1)) && [[ -f "$report" ]]; then' in check["run"]
    assert 'echo "found=true" >>"$GITHUB_OUTPUT"' in check["run"]
    assert workflow["jobs"]["check"]["outputs"]["found"] == "${{ steps.check.outputs.found }}"
    env = check["env"]
    for name in ("CONFLUENCE_EMAIL", "CONFLUENCE_API_TOKEN"):
        assert env[name] == f"${{{{ secrets.{name} }}}}"


def test_the_terraform_plan_reports_red_and_green_with_what_each_plan_found() -> None:
    """Either plan red is reported, green needs a plan that ran and none cancelled; which issue
    (PT-342) scripts/terraform-plan-report.sh decides from each plan's result and kind."""
    report = _report("terraform-plan.yml")
    assert report["needs"] == ["foundation", "aws-foundation"]
    assert (
        "!contains(needs.*.result, 'cancelled') && contains(needs.*.result, 'success')"
        in (report["if"])
    )
    step = report["steps"][-1]
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "GCP_RESULT": "${{ needs.foundation.result }}",
        "GCP_KIND": "${{ needs.foundation.outputs.kind }}",
        "GCP_PLAN": "${{ needs.foundation.outputs.summary }}",
        "AWS_RESULT": "${{ needs.aws-foundation.result }}",
        "AWS_KIND": "${{ needs.aws-foundation.outputs.kind }}",
        "AWS_PLAN": "${{ needs.aws-foundation.outputs.summary }}",
    }
    assert step["run"].strip() == "scripts/terraform-plan-report.sh"


def test_a_push_run_to_main_is_never_cancelled_and_a_red_one_is_reported() -> None:
    """PT-339: 13 of 39 push runs on main were cancelled by the next push, so a red main went
    unreported. A push run has its own group; only pull_request runs cancel in progress; a
    finished gate, red or green, reports (a cancelled one reports nothing)."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    group = "${{ github.workflow }}-${{ github.event_name == 'push' && github.sha || github.ref }}"
    assert workflow["concurrency"] == {
        "group": group,
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }
    report = _report("ci.yml")
    assert report["needs"] == "gate"
    for part in (
        "!cancelled()",
        "github.event_name == 'push'",
        "needs.gate.result == 'failure' || needs.gate.result == 'success'",
    ):
        assert part in report["if"]
    step = report["steps"][-1]
    assert step["env"]["COLOUR"] == "${{ needs.gate.result == 'success' && 'green' || 'red' }}"
    assert step["run"] == 'scripts/run-issue.sh "$COLOUR" "CI is red on main"'
