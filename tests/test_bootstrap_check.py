"""The bootstrap check (PT-286; deploy/platform/bootstrap-check/): its findings and its rights."""

import copy
import importlib.util
import io
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "deploy/platform/bootstrap-check"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check: Any = _load("bootstrap_check", DIR / "check.py")
gen: Any = _load("gen_bootstrap_expected", ROOT / "scripts/gen_bootstrap_expected.py")
EXPECTED: dict[str, Any] = json.loads((DIR / "expected.json").read_text())


def live_application() -> dict[str, Any]:
    """The Application as scripts/cluster.sh's platform() applies it."""
    app: dict[str, Any] = yaml.safe_load(
        (ROOT / "deploy/argocd/platform-bootstrap.yaml").read_text()
    )
    github = yaml.safe_load((ROOT / "platform.yaml").read_text())["github"]
    url = f"https://github.com/{github['org']}/{github['repo']}.git"
    app["spec"]["source"]["repoURL"] = url
    app["spec"]["source"]["targetRevision"] = "main"
    parameters = [
        {"name": name, "value": ("main" if name == "revision" else "x") if value is None else value}
        for name, value in EXPECTED["required"].items()
    ]
    app["spec"]["source"]["helm"]["valuesObject"] = {
        "revision": "main",
        "repoURL": url,
        "parameters": parameters,
    }
    return app


def parameters(app: dict[str, Any]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = app["spec"]["source"]["helm"]["valuesObject"]["parameters"]
    return found


def test_a_live_application_that_matches_git_has_no_differences() -> None:
    assert check.differences(live_application(), EXPECTED) == []


def test_a_missing_parameter_only_the_cluster_can_answer_is_a_difference() -> None:
    app = live_application()
    parameters(app)[:] = [p for p in parameters(app) if p["name"] != "arch"]
    (problem,) = check.differences(app, EXPECTED)
    assert "arch" in problem


@pytest.mark.parametrize("name", ["org", "repoURL", "components.argocd"])
def test_git_s_own_parameters_are_no_difference_stale_or_missing(name: str) -> None:
    """The root chart sets them over the cluster's copies (PT-352;
    test_bootstrap_self_managed.py), so an old one needs no `cluster.sh up`."""
    assert name not in EXPECTED["required"]
    app = live_application()
    parameters(app).append({"name": name, "value": "old"})
    app["spec"]["source"]["helm"]["valuesObject"]["repoURL"] = "https://github.com/old/old.git"
    assert check.differences(app, EXPECTED) == []


def test_a_changed_sync_policy_is_a_difference() -> None:
    app = live_application()
    app["spec"]["syncPolicy"]["automated"]["prune"] = True
    (problem,) = check.differences(app, EXPECTED)
    assert "syncPolicy" in problem


def test_a_parameter_cluster_sh_no_longer_passes_is_a_difference() -> None:
    app = live_application()
    parameters(app).append({"name": "components.gone", "value": "true"})
    (problem,) = check.differences(app, EXPECTED)
    assert "components.gone" in problem


@pytest.mark.parametrize(
    "name", ["components.apps", "profile", "appValues.shortly-staging.replicaCount"]
)
def test_an_optional_parameter_is_no_difference(name: str) -> None:
    app = live_application()
    parameters(app).append({"name": name, "value": "x"})
    assert check.differences(copy.deepcopy(app), EXPECTED) == []


def test_the_staging_replicas_parameter_is_optional_not_required() -> None:
    """PT-316: root_params passes appValues.shortly-staging.replicaCount only with
    STAGING_REPLICAS: the generator must read a name with a `-` in it, on a line that isn't
    an `if` line, as optional (a dispatched run's root has it; every other doesn't)."""
    name = "appValues.shortly-staging.replicaCount"
    found = gen.expected(ROOT)
    assert name in found["optional"]
    assert name not in found["required"]


def test_expected_json_is_what_the_generator_writes() -> None:
    assert (DIR / "expected.json").read_text() == gen.render(ROOT)


def _read_live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers_after: float) -> float:
    """Run read_live against an API server that answers once the clock reaches answers_after:
    a request before that hangs for its whole timeout. The wall clock jumps 16 minutes at its
    second reading (the laptop slept). Returns the clock when read_live ended."""
    clock, wall_readings = [0.0], [0]

    def wall() -> float:
        wall_readings[0] += 1
        return clock[0] + (16 * 60 if wall_readings[0] > 1 else 0)

    def urlopen(request: Any, timeout: float, context: Any) -> io.BytesIO:
        if clock[0] < answers_after:
            clock[0] += timeout
            raise TimeoutError("timed out")
        return io.BytesIO(b"{}")

    (tmp_path / "token").write_text("t")
    monkeypatch.setattr(check, "SA", str(tmp_path))
    monkeypatch.setattr(check.ssl, "create_default_context", lambda cafile: None)
    monkeypatch.setattr(check.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(check.time, "time", wall)
    monkeypatch.setattr(check.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(check.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    try:
        check.read_live()
    except TimeoutError:
        assert answers_after == float("inf")
    return clock[0]


def test_the_wait_for_the_api_server_does_not_count_a_laptop_sleep(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _read_live(monkeypatch, tmp_path, answers_after=100) == 120


def test_the_check_gives_up_on_an_api_server_that_never_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    waited = _read_live(monkeypatch, tmp_path, answers_after=float("inf"))
    # The wait, one pause and one last request.
    assert check.REACH_WITHIN < waited <= check.REACH_WITHIN + 10 + 30


def test_the_job_deadline_is_a_backstop_that_ends_before_the_next_run() -> None:
    """PT-374: activeDeadlineSeconds counts sleep; 600 failed a run that slept before its pod
    started. concurrencyPolicy Forbid: a stuck run must be gone by the next day's."""
    docs = list(yaml.safe_load_all((DIR / "bootstrap-check.yaml").read_text()))
    (cron,) = (d for d in docs if d["kind"] == "CronJob")
    deadline = cron["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    assert 12 * 3600 <= deadline < 24 * 3600


def test_the_role_only_gets_the_one_application() -> None:
    docs = list(yaml.safe_load_all((DIR / "bootstrap-check.yaml").read_text()))
    (role,) = (d for d in docs if d["kind"] == "Role")
    (rule,) = role["rules"]
    assert rule["resources"] == ["applications"]
    assert rule["resourceNames"] == ["platform-bootstrap"]
    assert rule["verbs"] == ["get"]


def test_the_cronjob_runs_locked_down_from_the_generated_configmap() -> None:
    docs = list(yaml.safe_load_all((DIR / "bootstrap-check.yaml").read_text()))
    (cron,) = (d for d in docs if d["kind"] == "CronJob")
    pod = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    kustomization = yaml.safe_load((DIR / "kustomization.yaml").read_text())
    (generator,) = kustomization["configMapGenerator"]
    assert sorted(generator["files"]) == ["check.py", "expected.json"]
    (volume,) = pod["volumes"]
    assert volume["configMap"]["name"] == generator["name"]
