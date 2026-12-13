"""scripts/check-prod-follows-staging.py (PT-175): prod names only a chart digest staging has
had on main, checked on a throwaway repo shaped like apps/, as CI sees a pull request (a
merge commit whose first parent is main). PT-189: and that staging ran healthy, which a fake
`gh` on PATH answers from the statuses a test posted; nothing reaches GitHub.
"""

import os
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


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _ran_healthy(repo: Path, sha: str) -> None:
    """What scripts/staging-status.py posts once shortly-staging is Synced and Healthy."""
    (repo.parent / "statuses" / sha).write_text("deploy/shortly-staging\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main, with staging and prod on OLD; outside it, a fake gh and the statuses it serves."""
    (tmp_path / "statuses").mkdir()
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin/gh"  # gh api repos/<repo>/commits/<sha>/status ...
    gh.write_text(
        '#!/bin/sh\n[ -e "$STATUSES/FAIL" ] && { echo "HTTP 401: Bad credentials" >&2; exit 1; }\n'
        'sha=$(echo "$2" | cut -d/ -f5)\ncat "$STATUSES/$sha" 2>/dev/null\nexit 0\n'
    )
    gh.chmod(0o755)
    tmp_path = tmp_path / "repo"
    tmp_path.mkdir()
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
    environment = os.environ | {
        "PATH": f"{repo.parent / 'bin'}:{os.environ['PATH']}",
        "STATUSES": str(repo.parent / "statuses"),
    }
    run = subprocess.run(
        ["python3", str(SCRIPT)],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    assert run.returncode == (1 if refused else 0), run.stderr
    return run.stdout


def test_prod_to_a_digest_staging_ran_healthy_passes(repo: Path) -> None:
    _pin(repo, "staging", NEW)
    _ran_healthy(repo, _commit(repo, "staging on NEW"))
    assert _pull_request(repo, prod=NEW) == ""


def test_prod_to_a_digest_staging_has_on_main_but_never_ran_healthy_is_refused(
    repo: Path,
) -> None:
    _pin(repo, "staging", NEW)
    pin = _commit(repo, "staging on NEW")
    out = _pull_request(repo, refused=True, prod=NEW)
    assert "shortly-staging has not run Synced and Healthy" in out
    assert pin[:7] in out


def test_a_status_on_an_earlier_pin_of_the_same_digest_counts(repo: Path) -> None:
    _pin(repo, "staging", NEW)
    _ran_healthy(repo, _commit(repo, "staging on NEW"))
    _pin(repo, "staging", OTHER)
    _commit(repo, "staging on OTHER")
    _pin(repo, "staging", NEW)
    _commit(repo, "staging back on NEW")
    assert _pull_request(repo, prod=NEW) == ""


def test_prod_back_to_a_digest_it_ran_passes_without_a_status(repo: Path) -> None:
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


def test_unreadable_statuses_refuse_with_the_reason(repo: Path) -> None:
    _pin(repo, "staging", NEW)
    _commit(repo, "staging on NEW")
    (repo.parent / "statuses" / "FAIL").touch()
    out = _pull_request(repo, refused=True, prod=NEW)
    assert "can't read the pin commits' statuses: HTTP 401: Bad credentials" in out
