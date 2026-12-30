"""scripts/check-apps.py step 4 (PT-325): a tool of this repo renders with the checkout's values.

Argo CD renders a tool (servicemonitor, dbcanary) with its pinned chart and this repo's values
at `main`. A PR's own values change must be in what CI renders, so values whose repoURL is
this repo are read from the working tree, never fetched; an app repo's are still fetched at
the revision its env file names. helm is faked: the test sees the values files it is given.
"""

import importlib.util
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
VALUES = "tools/sometool/deploy/envs/ops.yaml"

_spec = importlib.util.spec_from_file_location("check_apps", ROOT / "scripts/check-apps.py")
assert _spec
assert _spec.loader
check_apps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_apps)


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    errors, app_envs = list(check_apps.errors), dict(check_apps.app_envs)
    check_apps.errors.clear()
    yield
    check_apps.errors[:] = errors
    check_apps.app_envs.clear()
    check_apps.app_envs.update(app_envs)


def _repo(tmp_path: Path, repo_url: str) -> Path:
    """A checkout holding one ops env file for `sometool`, its project and its values."""
    app_dir = tmp_path / "apps/sometool"
    (app_dir / "envs").mkdir(parents=True)
    env: dict[str, Any] = {
        "app": "sometool",
        "env": "ops",
        "chart": {"version": "1.12.2", "digest": "sha256:" + "1" * 64},
        "values": {"repoURL": repo_url, "revision": "main", "files": [VALUES]},
    }
    (app_dir / "envs/ops.yaml").write_text(yaml.safe_dump(env))
    project = {
        "spec": {
            "destinations": [{"namespace": "sometool-ops"}],
            "clusterResourceWhitelist": [
                {"group": "", "kind": "Namespace", "name": "sometool-ops"}
            ],
            "sourceRepos": [check_apps.CHART, repo_url, check_apps.PLATFORM],
        }
    }
    (app_dir / "project.yaml").write_text(yaml.safe_dump(project))
    values = tmp_path / VALUES
    values.parent.mkdir(parents=True)
    values.write_text("replicas: 3 # changed in this PR\n")
    return app_dir / "envs/ops.yaml"


def _render(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_file: Path) -> list[str]:
    """Run check() on env_file with helm faked; the values helm template was given."""
    given: list[str] = []

    def helm(*cmd: str) -> str:
        if cmd[1] == "show":
            return "version: 1.12.2\n"
        given.extend(Path(cmd[i + 1]).read_text() for i, a in enumerate(cmd) if a == "--values")
        return "kind: ConfigMap\nmetadata:\n  name: sometool\n"

    monkeypatch.setattr(check_apps, "ROOT", tmp_path)
    monkeypatch.setattr(check_apps, "run", helm)
    out = tmp_path / "out"
    out.mkdir()
    check_apps.check(env_file, out)
    assert check_apps.errors == []
    return given


def test_this_repos_values_render_from_the_working_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def no_network(*_: object, **__: object) -> None:
        raise AssertionError("fetched a values file of this repo over the network")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    env_file = _repo(tmp_path, check_apps.PLATFORM)
    assert _render(monkeypatch, tmp_path, env_file) == ["replicas: 3 # changed in this PR\n"]


def test_an_app_repos_values_are_fetched_at_their_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fetched: list[str] = []

    class Response:
        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def read(self) -> bytes:
            return b"replicas: 1 # the app repo's\n"

    def urlopen(url: str, timeout: int) -> Response:
        fetched.append(url)
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    env_file = _repo(tmp_path, "https://github.com/someorg/someapp.git")
    assert _render(monkeypatch, tmp_path, env_file) == ["replicas: 1 # the app repo's\n"]
    assert fetched == [f"https://raw.githubusercontent.com/someorg/someapp/main/{VALUES}"]


@pytest.mark.parametrize(("version", "errors"), [("1.15.0", 0), ("1.16.0", 1)])
def test_a_chart_with_a_sample_limit_must_render_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: str, errors: int
) -> None:
    """PT-379: an app on an older chart has no limit to render, so it isn't held to one."""
    env_file = _repo(tmp_path, check_apps.PLATFORM)
    env_file.write_text(env_file.read_text().replace("1.12.2", version))

    def helm(*cmd: str) -> str:
        if cmd[1] == "show":
            return f"version: {version}\n"
        return "kind: ServiceMonitor\nmetadata:\n  name: sometool\nspec: {}\n"

    monkeypatch.setattr(check_apps, "ROOT", tmp_path)
    monkeypatch.setattr(check_apps, "run", helm)
    out = tmp_path / "out"
    out.mkdir()
    check_apps.check(env_file, out)
    assert len(check_apps.errors) == errors, check_apps.errors
