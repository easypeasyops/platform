"""A rerun of a cloud run's teardown alone (PT-395): .github/workflows/cloud-run.yml.

The job `teardown` rerun by itself is a later attempt than the one that made the cluster. The
steps' scripts run as the runner runs them (`bash -e`, no pipefail), with a fake terraform and,
where the calls matter, a fake scripts/cloud-run.sh. Nothing here calls a cloud.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RUN = "52393476323"
START = "2026-12-28T10:00:00Z"
# macOS's bash 3.2 has no mapfile (`mapfile -t <name>` only, as the workflow calls it).
MAPFILE = (
    'mapfile() { local l; eval "$2=()"; while IFS= read -r l; do eval "$2+=(\\"\\$l\\")"; done; }'
)
STATE_STEP = "The state holds what the run made"


def _workflow() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/cloud-run.yml").read_text())
    return loaded


def _step(name_or_id: str, job: str = "teardown") -> dict[str, Any]:
    steps: list[dict[str, Any]] = _workflow()["jobs"][job]["steps"]
    found = [s for s in steps if name_or_id in (s.get("id"), s.get("name"))]
    assert found, f"the {job} job has no step {name_or_id!r}"
    return found[0]


def _filled(text: str, context: dict[str, str]) -> str:
    """The expressions in `text`: a name, or `||` between names and format(); unset is empty."""

    def value(match: re.Match[str]) -> str:
        for part in match[1].split(" || "):
            call = re.fullmatch(r"format\('([^']*)', (.*)\)", part)
            if call:
                return call[1].format(*(context.get(a, "") for a in call[2].split(", ")))
            if context.get(part):
                return context[part]
        return ""

    return re.sub(r"\$\{\{\s*(.*?)\s*\}\}", value, text)


def _github(attempt: int) -> dict[str, str]:
    return {"github.run_id": RUN, "github.run_attempt": str(attempt)}


def _bash(
    script: str, tmp_path: Path, env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-e", "-c", script],
        env={"PATH": f"{tmp_path}:{os.environ['PATH']}"} | env,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _fake(path: Path, body: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/usr/bin/env bash\n{body}\n")
    path.chmod(0o755)


def _run_job_outputs(attempt: int, tmp_path: Path) -> dict[str, str]:
    """What the run job hands on as `attempt`, its cluster made: its real first step run."""
    workflow = _workflow()
    written = tmp_path / "output"
    written.write_text("")
    done = _bash(
        _step("start", "run")["run"],
        tmp_path,
        {
            "RUN_ID": _filled(workflow["env"]["RUN_ID"], _github(attempt)),
            "GITHUB_OUTPUT": str(written),
            "GITHUB_ENV": str(tmp_path / "env"),
            "RUNNER_TEMP": str(tmp_path),
            "STAGING_REPLICAS": "",
        },
        tmp_path,
    )
    assert done.returncode == 0, done.stderr
    context = {"steps.create.outcome": "success"}
    for line in written.read_text().splitlines():
        key, _, value = line.partition("=")
        context[f"steps.start.outputs.{key}"] = value
    outputs = workflow["jobs"]["run"]["outputs"]
    return {name: _filled(expr, context) for name, expr in outputs.items()}


def _teardown_context(attempt: int, outputs: dict[str, str]) -> dict[str, str]:
    return _github(attempt) | {f"needs.run.outputs.{k}": v for k, v in outputs.items()}


def _teardown_run_id(context: dict[str, str]) -> str:
    """RUN_ID as the teardown job's steps see it: the job's env over the workflow's."""
    workflow = _workflow()
    env = workflow["env"] | workflow["jobs"]["teardown"].get("env", {})
    return _filled(env["RUN_ID"], context)


def _state_given_to_init(
    provider: str, attempt: int, outputs: dict[str, str], tmp_path: Path
) -> list[str]:
    """Teardown's Init as `attempt`, with the real cloud-run.sh: the backend settings
    terraform init got."""
    calls = tmp_path / "terraform-calls"
    _fake(tmp_path / "terraform", f'printf "%s\\n" "$@" >>"{calls}"')
    done = _bash(
        f"{MAPFILE}\n{_step('init')['run']}",
        tmp_path,
        {
            "PROVIDER": provider,
            "RUN_ID": _teardown_run_id(_teardown_context(attempt, outputs)),
            "STATE_BUCKET": "bucket",
            "TF_ROOT": "tf",
        },
        ROOT,
    )
    assert done.returncode == 0, done.stderr
    return [a for a in calls.read_text().splitlines() if re.match(r"-backend-config=(key|pre)", a)]


def _key(provider: str, attempt: int) -> list[str]:
    run_id = f"gh-{RUN}-{attempt}"
    if provider == "gke":
        return [f"-backend-config=prefix=gke/{run_id}"]
    return [f"-backend-config=key=eks/{run_id}/terraform.tfstate"]


@pytest.mark.parametrize("provider", ["gke", "eks"])
def test_a_teardown_rerun_alone_reads_the_state_of_the_attempt_that_ran(
    provider: str, tmp_path: Path
) -> None:
    """GitHub keeps the run job's outputs of attempt 1 when only `teardown` is rerun."""
    outputs = _run_job_outputs(1, tmp_path)
    assert _state_given_to_init(provider, 2, outputs, tmp_path) == _key(provider, 1)


@pytest.mark.parametrize("provider", ["gke", "eks"])
def test_a_full_rerun_tears_down_its_own_attempt(provider: str, tmp_path: Path) -> None:
    """The run job ran again: it hands on the later attempt's ID, and whether Create ran."""
    outputs = _run_job_outputs(2, tmp_path)
    assert (outputs.get("run-id"), outputs.get("create")) == (f"gh-{RUN}-2", "success")
    assert _state_given_to_init(provider, 2, outputs, tmp_path) == _key(provider, 2)


@pytest.mark.parametrize("provider", ["gke", "eks"])
def test_without_the_run_jobs_outputs_the_teardown_takes_its_own_attempt(
    provider: str, tmp_path: Path
) -> None:
    """The run job's runner lost: it handed nothing on."""
    assert _state_given_to_init(provider, 2, {}, tmp_path) == _key(provider, 2)


STATES = {
    "no-state": "",
    "no-resources": '{"version": 4, "resources": []}',
    "data-only": '{"resources": [{"mode": "data", "type": "google_project"}]}',
    "managed": '{"resources": [{"mode": "data"}, {"mode": "managed", "type": "x"}]}',
}


@pytest.mark.parametrize("create", ["skipped", "failure", "success", "cancelled", ""])
@pytest.mark.parametrize("state", [*STATES, "pull-fails"])
def test_an_empty_state_passes_only_when_the_run_made_nothing(
    state: str, create: str, tmp_path: Path
) -> None:
    """A state with nothing managed is right only if Create never ran or failed before making
    anything; a state that can't be read says nothing, whatever Create did."""
    step = _step(STATE_STEP)
    calls = tmp_path / "terraform-calls"
    (tmp_path / "state").write_text(STATES.get(state, ""))
    answer = "exit 1" if state == "pull-fails" else f'cat "{tmp_path}/state"'
    _fake(tmp_path / "terraform", f'echo "$*" >>"{calls}"\n{answer}')
    context = _teardown_context(2, {"create": create})
    env = {k: _filled(str(v), context) for k, v in step.get("env", {}).items()}
    assert env.get("CREATE") == create
    done = _bash(step["run"], tmp_path, env | {"TF_ROOT": "tf"}, tmp_path)
    assert calls.read_text().splitlines() == ["-chdir=tf state pull"]
    passes = state == "managed" or (state != "pull-fails" and create in ("skipped", "failure"))
    assert (done.returncode == 0) == passes, done.stdout + done.stderr


def test_the_state_is_checked_between_the_drain_and_the_destroy() -> None:
    """After the drain, which can take what a partial state holds, and before it is destroyed."""
    step = _step(STATE_STEP)
    assert step["if"] == "always() && steps.init.outcome == 'success'"
    names = [s.get("name") for s in _workflow()["jobs"]["teardown"]["steps"]]
    order = ["Drain what Kubernetes made in the cloud", STATE_STEP, "Destroy the cluster"]
    at = [names.index(n) for n in order]
    assert at == sorted(at)


@pytest.mark.parametrize("left_by", [None, 1, 2])
def test_every_attempts_leftovers_are_looked_for(left_by: int | None, tmp_path: Path) -> None:
    """An earlier attempt's cluster must not outlive a green rerun; one attempt's leftovers
    don't stop the look at the next."""
    step = _step("Nothing left in the cloud")
    calls = tmp_path / "cloud-run-calls"
    left = f"gh-{RUN}-{left_by}"
    _fake(tmp_path / "scripts/cloud-run.sh", f'echo "$*" >>"{calls}"\n[[ $3 != {left} ]]')
    context = _teardown_context(2, {"run-id": f"gh-{RUN}-1", "start": START})
    done = _bash(
        step["run"],
        tmp_path,
        {k: _filled(str(v), context) for k, v in step.get("env", {}).items()}
        | {
            "PROVIDER": "gke",
            "RUN_ID": _teardown_run_id(context),
            "GITHUB_RUN_ID": RUN,
            "GITHUB_RUN_ATTEMPT": "2",
        },
        tmp_path,
    )
    assert (done.returncode != 0) == (left_by is not None), done.stdout + done.stderr
    assert calls.read_text().splitlines() == [f"gke leftovers gh-{RUN}-{n} {START}" for n in (1, 2)]
