"""The extra GKE slots (PT-351): scripts/gke-slot.sh starts gke-e2e.yml only when main
holds something the run installs that no GKE run has included. gh is a fake."""

import importlib.util
import json
import os
import re
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"
VALUES = "deploy/argocd/platform/values.yaml"
CHART = "charts/service/values.yaml"
ELSEWHERE = ("docs/RUNBOOK.md", "tests/x.py", "apps/a/envs/prod.yaml")
EKS = "deploy/profiles/eks/values.yaml"
START = "workflow run gke-e2e.yml --ref main"
GREEN = ("completed", "success", "old")
RUNNING = ("in_progress", "", "old")


def _git(repo: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    cmd = ["git", *who, *args]
    return subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: tuple[str, ...], text: str) -> str:
    for name in files:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", text)
    return _git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    ("runs", "changed", "args", "says", "starts"),
    [
        pytest.param([GREEN], (VALUES,), ["--start"], VALUES, True, id="change-starts"),
        pytest.param([GREEN], (VALUES,), [], "would start", False, id="dry-run"),
        pytest.param([GREEN], (*ELSEWHERE, EKS), ["--start"], "nothing new", False, id="others"),
        pytest.param(
            [("completed", "cancelled", "head"), ("completed", "failure", "old")],
            (CHART,),
            ["--start"],
            CHART,
            True,
            id="cancelled-is-no-baseline",
        ),
        pytest.param(
            [("in_progress", "", "head")],
            (VALUES,),
            ["--start"],
            "nothing new",
            False,
            id="running-has-it",
        ),
        pytest.param([RUNNING], (VALUES,), ["--start"], VALUES, True, id="queues-behind-one"),
        pytest.param(
            [("queued", "", "old"), RUNNING],
            (VALUES,),
            ["--start"],
            "waiting",
            False,
            id="one-already-waiting",
        ),
        pytest.param([], (VALUES,), ["--start"], "no GKE run on main yet", True, id="no-runs"),
        pytest.param(
            [("completed", "success", "unknown")],
            (VALUES,),
            ["--start"],
            "",
            False,
            id="unknown-baseline",
        ),
    ],
)
def test_the_slot_starts_a_run_only_for_something_untested(
    tmp_path: Path,
    runs: list[tuple[str, str, str]],
    changed: tuple[str, ...],
    args: list[str],
    says: str,
    starts: bool,
) -> None:
    repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    bin_dir.mkdir()
    _git(repo, "init", "-q")
    shas = {"old": _commit(repo, (VALUES, CHART), "before"), "unknown": "f" * 40}
    shas["head"] = _commit(repo, changed, "after")
    listed = [
        {"databaseId": n, "status": s, "conclusion": c, "headSha": shas[at], "url": f"u/{n}"}
        for n, (s, c, at) in enumerate(runs)
    ]
    (bin_dir / "runs.json").write_text(json.dumps(listed))
    calls = bin_dir / "calls"
    gh = bin_dir / "gh"
    gh.write_text(
        f'#!/usr/bin/env bash\necho "$*" >>"{calls}"\n'
        f'case "$*" in "run list"*gke-e2e.yml*) cat "{bin_dir}/runs.json" ;; esac\n'
    )
    gh.chmod(0o755)
    run = subprocess.run(
        [ROOT / "scripts/gke-slot.sh", *args],
        cwd=repo,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (run.returncode == 0) is bool(says), run.stderr
    assert says in run.stdout
    made = calls.read_text().splitlines() if calls.exists() else []
    assert [c for c in made if c.startswith("workflow run")] == ([START] if starts else [])


def _workflow(name: str) -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text())
    return loaded


def test_the_slots_are_wednesday_and_friday_or_by_hand() -> None:
    on = _workflow("gke-slots.yml")[True]
    assert on["schedule"] == [{"cron": "41 13 * * 3,5"}]
    assert "workflow_dispatch" in on
    assert "push" not in on


def test_with_the_slots_gke_is_never_more_than_three_days_apart() -> None:
    spec = importlib.util.spec_from_file_location(
        "schedule_watch", ROOT / "scripts/schedule-watch.py"
    )
    assert spec is not None
    assert spec.loader is not None
    watch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watch)
    crons = [
        s["cron"]
        for name in ("gke-e2e.yml", "gke-slots.yml")
        for s in _workflow(name)[True]["schedule"]
    ]
    assert watch.period(crons) <= timedelta(days=3)


def test_the_slot_job_is_dormant_without_gcp_and_only_a_schedule_surely_starts() -> None:
    workflow = _workflow("gke-slots.yml")
    (job,) = workflow["jobs"].values()
    assert workflow["permissions"] == {"contents": "read", "actions": "write"}
    assert "vars.GCP_WORKLOAD_IDENTITY_PROVIDER != ''" in job["if"]
    (checkout,) = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False
    (step,) = [s for s in job["steps"] if "scripts/gke-slot.sh" in s.get("run", "")]
    text = "\n".join([step["run"], *map(str, step.get("env", {}).values())])
    expression = r"\$\{\{.*?\}\}"
    assert any(
        "--start" in e and "github.event_name == 'schedule'" in e
        for e in re.findall(expression, text)
    )
    assert "--start" not in re.sub(expression, "", text)


def test_a_merge_that_waits_for_a_slot_starts_no_run_of_its_own() -> None:
    paths = set(_workflow("gke-e2e.yml")[True]["push"]["paths"])
    assert not paths & {"deploy/argocd/**", "deploy/platform/**", "charts/service/**"}
