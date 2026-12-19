"""scripts/terraform-plan-report.sh (PT-342): terraform-plan.yml's report job picks the issue.
A merge that awaits its by-hand apply is "Terraform plan awaits apply of <sha>", not drift;
a plan that differs from main for another reason, or failed, is "Terraform plan is red"; a
green run closes whichever is open.

The script is copied next to a fake `run-issue.sh`, and `gh` is a fake on PATH: `gh issue
list` prints the open awaiting issues (number, tab, title), and every call of either is
recorded.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SHA = "0123abc"
RED = "Terraform plan is red"
AWAITING = "Terraform plan awaits apply of "
GCP = "The GCP foundation awaits the apply of 0123abc, which would change:\n- update `a.b`"
AWS = "The AWS foundation differs from main (a change made in the cloud, ...):\n- outputs only"
SUPERSEDED = f"Superseded: main at {SHA} awaits the apply now."
OK = {"result": "success", "kind": "", "plan": ""}


def _job(result: str, kind: str = "", plan: str = "") -> dict[str, str]:
    return {"result": result, "kind": kind, "plan": plan}


def _report(
    tmp_path: Path,
    gcp: dict[str, str] = OK,
    aws: dict[str, str] = OK,
    open_issues: tuple[str, ...] = (),
) -> tuple[int, list[list[str]]]:
    """Each call, `gh` or run-issue.sh, as its argument list, prefixed by who was called.
    `open_issues`: the lines `gh issue list` prints."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "scripts/terraform-plan-report.sh", scripts)
    calls = tmp_path / "calls"
    record = f"printf '%s\\x1f' \"$@\" >>{calls}; printf '\\x1e' >>{calls}"
    run_issue = scripts / "run-issue.sh"
    run_issue.write_text(f'#!/usr/bin/env bash\nset -- run-issue "$@"\n{record}\n')
    run_issue.chmod(0o755)
    (tmp_path / "open").write_text("".join(f"{line}\n" for line in open_issues))
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        'set -- gh "$@"\n'
        f"{record}\n"
        f'if [[ "$2 $3" == "issue list" ]]; then cat {tmp_path}/open; fi\n'
    )
    gh.chmod(0o755)
    run = subprocess.run(
        [scripts / "terraform-plan-report.sh"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_SHA": SHA,
            "GH_REPO": "easypeasyops/platform",
            "GH_TOKEN": "token",
            "GCP_RESULT": gcp["result"],
            "GCP_KIND": gcp["kind"],
            "GCP_PLAN": gcp["plan"],
            "AWS_RESULT": aws["result"],
            "AWS_KIND": aws["kind"],
            "AWS_PLAN": aws["plan"],
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    text = calls.read_text() if calls.exists() else ""
    records = [r.rstrip("\x1f").split("\x1f") for r in text.split("\x1e") if r]
    # Listing the open awaiting issues is how the script looks, not what it does.
    return run.returncode, [r for r in records if r[1:3] != ["issue", "list"]]


def test_it_looks_for_the_open_awaiting_issues_by_title(tmp_path: Path) -> None:
    _report(tmp_path)
    list_call = (tmp_path / "calls").read_text().split("\x1e")[0].split("\x1f")
    assert list_call[:4] == ["gh", "issue", "list", "--state"]
    assert "open" in list_call
    assert '"Terraform plan awaits apply of" in:title' in list_call
    assert "number,title" in list_call


def test_a_green_run_closes_the_red_issue_and_every_awaiting_one(tmp_path: Path) -> None:
    code, calls = _report(tmp_path, open_issues=(f"7\t{AWAITING}abc", f"9\t{AWAITING}def"))
    assert code == 0
    assert calls == [
        ["run-issue", "green", RED],
        ["run-issue", "green", f"{AWAITING}abc"],
        ["run-issue", "green", f"{AWAITING}def"],
    ]


def test_a_skipped_plan_beside_a_green_one_is_green(tmp_path: Path) -> None:
    _, calls = _report(tmp_path, gcp=_job("skipped"))
    assert calls == [["run-issue", "green", RED]]


def test_a_pending_apply_files_its_issue_under_the_sha(tmp_path: Path) -> None:
    _, calls = _report(tmp_path, aws=_job("failure", "pending", AWS))
    assert calls == [["run-issue", "found", f"{AWAITING}{SHA}", AWS]]


def test_a_pending_apply_supersedes_the_awaiting_issues_of_earlier_merges(
    tmp_path: Path,
) -> None:
    _, calls = _report(
        tmp_path,
        gcp=_job("failure", "pending", GCP),
        open_issues=(f"7\t{AWAITING}old", f"8\t{AWAITING}{SHA}", f"9\t{AWAITING}older"),
    )
    assert calls == [
        ["gh", "issue", "close", "7", "--comment", SUPERSEDED],
        ["gh", "issue", "close", "9", "--comment", SUPERSEDED],
        ["run-issue", "found", f"{AWAITING}{SHA}", GCP],
    ]


@pytest.mark.parametrize("aws_kind", ["pending", "changes"])
def test_pending_beside_pending_or_changes_is_one_report_of_both(
    tmp_path: Path, aws_kind: str
) -> None:
    _, calls = _report(tmp_path, _job("failure", "pending", GCP), _job("failure", aws_kind, AWS))
    assert calls == [["run-issue", "found", f"{AWAITING}{SHA}", f"{GCP}\n\n{AWS}"]]


def test_the_detail_leaves_out_a_plan_that_said_nothing(tmp_path: Path) -> None:
    _, calls = _report(tmp_path, gcp=_job("success"), aws=_job("failure", "pending", AWS))
    assert calls[-1][-1] == AWS


def test_the_weekly_run_while_an_apply_waits_comments_there(tmp_path: Path) -> None:
    _, calls = _report(
        tmp_path,
        aws=_job("failure", "changes", AWS),
        open_issues=(f"7\t{AWAITING}first", f"9\t{AWAITING}second"),
    )
    assert calls == [["run-issue", "found", f"{AWAITING}first", AWS]]


def test_changes_with_no_awaiting_issue_open_is_red(tmp_path: Path) -> None:
    _, calls = _report(tmp_path, aws=_job("failure", "changes", AWS))
    assert calls == [["run-issue", "red", RED, AWS]]


@pytest.mark.parametrize(
    "other",
    [
        _job("failure", "failed", "The GCP foundation's plan failed (exit 1): see the run."),
        _job("failure", "", ""),
    ],
    ids=["a failed plan", "a job that failed before its plan"],
)
@pytest.mark.parametrize("kind", ["pending", "changes"])
def test_a_plan_that_failed_makes_the_run_red_whatever_the_other_found(
    tmp_path: Path, kind: str, other: dict[str, str]
) -> None:
    detail = "\n\n".join(p for p in (other["plan"], AWS) if p)
    _, calls = _report(
        tmp_path,
        gcp=other,
        aws=_job("failure", kind, AWS),
        open_issues=(f"7\t{AWAITING}old",),
    )
    assert calls == [["run-issue", "red", RED, detail]]


def test_a_failed_plan_alone_is_red(tmp_path: Path) -> None:
    plan = "The AWS foundation's plan failed (exit 1): see the run."
    _, calls = _report(tmp_path, aws=_job("failure", "failed", plan))
    assert calls == [["run-issue", "red", RED, plan]]
