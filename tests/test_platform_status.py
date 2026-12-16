"""scripts/platform-status.py: does the cluster run a platform commit yet? (PT-312)

The script runs from a temporary platform copy that is a git repo of three empty commits
(A, B, C), against a stub kubectl on PATH that prints canned Applications. Every revision is
a real local commit, so the script never fetches. No cluster, no network, no Docker.
"""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
THIS = "https://github.com/easypeasyops/platform"
OTHER = "https://github.com/easypeasyops/links"
DIGEST = "sha256:" + "c" * 64
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


@dataclass
class Repo:
    path: Path
    a: str
    b: str
    c: str


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(path), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **GIT_ENV},
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    path = tmp_path / "repo"
    (path / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/platform-status.py", path / "scripts/platform-status.py")
    shutil.copy(ROOT / "platform.yaml", path / "platform.yaml")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text('#!/usr/bin/env bash\nprintf %s "$FAKE_APPS"\n')
    kubectl.chmod(0o755)
    _git(path, "init", "--quiet")
    shas = []
    for msg in "ABC":
        _git(path, "commit", "--quiet", "--allow-empty", "-m", msg)
        shas.append(_git(path, "rev-parse", "HEAD"))
    return Repo(path, *shas)


def app(
    name: str,
    revision: str | list[str],
    *,
    urls: tuple[str, ...] = (THIS,),
    sync: str = "Synced",
    health: str = "Healthy",
) -> dict[str, Any]:
    revisions = [revision] if isinstance(revision, str) else revision
    spec: dict[str, Any] = {"sources": [{"repoURL": u} for u in urls]}
    sync_status: dict[str, Any] = {"status": sync, "revisions": revisions}
    return {
        "metadata": {"name": name},
        "spec": spec,
        "status": {"sync": sync_status, "health": {"status": health}},
    }


def run(repo: Repo, apps: list[dict[str, Any]], *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        **GIT_ENV,
        "PATH": f"{repo.path.parent / 'bin'}:{os.environ['PATH']}",
        "FAKE_APPS": json.dumps({"items": apps}),
    }
    return subprocess.run(
        [sys.executable, str(repo.path / "scripts/platform-status.py"), *args],
        capture_output=True,
        text=True,
        env=env,
    )


def test_all_applications_at_the_commit_is_done(repo: Repo) -> None:
    result = run(repo, [app("one", repo.c), app("two", repo.c)], repo.c)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("done: ")


def test_an_application_at_a_descendant_is_done(repo: Repo) -> None:
    """main moves while you wait: asking for B, an app at C already runs it."""
    result = run(repo, [app("one", repo.c)], repo.b)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("done: ")


def test_an_application_at_an_ancestor_is_named_and_fails(repo: Repo) -> None:
    result = run(repo, [app("fresh", repo.c), app("stale", repo.a)], repo.c)
    assert result.returncode == 1
    assert result.stdout.startswith("stale: source 0 at " + repo.a)
    assert "fresh" not in result.stdout
    assert "not done" in result.stderr


def test_a_multi_source_application_compares_only_this_repos_index(repo: Repo) -> None:
    multi = app("multi", [DIGEST, repo.c], urls=("oci://ghcr.io/easypeasyops/charts/svc", THIS))
    result = run(repo, [multi], repo.c)
    assert result.returncode == 0, result.stderr


def test_a_multi_source_application_lags_when_this_repos_index_does(repo: Repo) -> None:
    multi = app("multi", [DIGEST, repo.a], urls=("oci://ghcr.io/easypeasyops/charts/svc", THIS))
    result = run(repo, [multi], repo.c)
    assert result.returncode == 1
    assert "multi: source 1 at " + repo.a in result.stdout


def test_an_application_from_other_repos_is_ignored(repo: Repo) -> None:
    other = app("other", "deadbeef", urls=(OTHER,), sync="OutOfSync", health="Degraded")
    result = run(repo, [app("ours", repo.c), other], repo.c)
    assert result.returncode == 0, result.stderr
    assert "other" not in result.stdout
    assert "all 1 Applications" in result.stdout


@pytest.mark.parametrize(
    ("sync", "health", "why"),
    [
        ("OutOfSync", "Healthy", "sync is OutOfSync"),
        ("Synced", "Progressing", "health is Progressing"),
    ],
)
def test_not_synced_or_not_healthy_at_the_commit_fails(
    repo: Repo, sync: str, health: str, why: str
) -> None:
    result = run(repo, [app("one", repo.c, sync=sync, health=health)], repo.c)
    assert result.returncode == 1
    assert f"one: {why}" in result.stdout


@pytest.mark.parametrize("url", [THIS, THIS + ".git", THIS + "/"])
def test_the_repo_url_counts_with_or_without_dot_git(repo: Repo, url: str) -> None:
    result = run(repo, [app("one", repo.a, urls=(url,))], repo.c)
    assert result.returncode == 1
    assert "one: source 0 at " + repo.a in result.stdout


def test_an_unknown_commit_fails(repo: Repo) -> None:
    result = run(repo, [app("one", repo.c)], "0" * 40)
    assert result.returncode != 0
    assert "is no commit here" in result.stderr
