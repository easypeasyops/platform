"""scripts/check-prod-follows-staging.py (PT-175): prod names only a chart digest staging has
had on main, checked on a throwaway repo shaped like apps/, as CI sees a pull request (a
merge commit whose first parent is main).
"""

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/check-prod-follows-staging.py"
OLD, NEW, OTHER = ("sha256:" + c * 64 for c in "abc")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _pin(repo: Path, env: str, digest: str) -> None:
    path = repo / f"apps/shortly/envs/{env}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"app: shortly\nenv: {env}\nchart:\n  version: 1.0.0\n  digest: {digest}\n")


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main, with staging and prod on OLD."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _pin(tmp_path, "staging", OLD)
    _pin(tmp_path, "prod", OLD)
    _commit(tmp_path, "both on OLD")
    return tmp_path


def _pull_request(repo: Path, refused: bool = False, **pins: str) -> str:
    """The PR's merge commit, as CI checks it out; returns the script's output."""
    _git(repo, "switch", "-q", "-c", "pr")
    for env, digest in pins.items():
        _pin(repo, env, digest)
    _commit(repo, "the PR")
    _git(repo, "switch", "-q", "main")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "pr")
    run = subprocess.run(
        ["python3", str(SCRIPT)], cwd=repo, capture_output=True, text=True, check=False
    )
    assert run.returncode == (1 if refused else 0), run.stderr
    return run.stdout


def test_prod_to_a_digest_staging_has_on_main_passes(repo: Path) -> None:
    _pin(repo, "staging", NEW)
    _commit(repo, "staging on NEW")
    assert _pull_request(repo, prod=NEW) == ""


def test_prod_back_to_a_digest_staging_had_passes(repo: Path) -> None:
    _pin(repo, "staging", NEW)
    _commit(repo, "staging on NEW")
    _pin(repo, "prod", NEW)
    _commit(repo, "prod on NEW")
    assert _pull_request(repo, prod=OLD) == ""


def test_prod_to_a_digest_staging_never_had_is_refused_naming_both(repo: Path) -> None:
    out = _pull_request(repo, refused=True, prod=NEW)
    assert out.startswith("::error::apps/shortly/envs/prod.yaml sets chart " + NEW)
    assert f"(it has {OLD})" in out


def test_staging_and_prod_in_one_pull_request_is_refused(repo: Path) -> None:
    out = _pull_request(repo, refused=True, staging=NEW, prod=NEW)
    assert "has not had on main" in out


def test_a_change_that_leaves_prod_alone_passes(repo: Path) -> None:
    assert _pull_request(repo, staging=OTHER) == ""
