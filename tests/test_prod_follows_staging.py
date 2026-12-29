"""scripts/check-prod-follows-staging.py (PT-175): prod names only a chart digest staging has
had on main, checked on a throwaway repo shaped like apps/, as CI sees a pull request (a
merge commit whose first parent is main). PT-189: and that staging ran healthy, which a fake
`gh` on PATH answers from the statuses a test posted; nothing reaches GitHub.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check-prod-follows-staging.py"
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
OWNER = CONFIG["owner"]["github"]
# Who may post, as the check names them: the GitHub App platform.yaml names (PT-290).
POSTER = f"{CONFIG['stagingStatus']['app']}[bot]"
OLD, NEW, OTHER = ("sha256:" + c * 64 for c in "abc")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _pin(repo: Path, env: str, digest: str) -> None:
    path = repo / f"apps/shortly/envs/{env}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"app: shortly\nenv: {env}\nchart:\n  version: 1.0.0\n  digest: {digest}\n")


def _retired(repo: Path, *digests: str, text: str | None = None) -> None:
    """apps/shortly/retired-digests.yaml (PT-314): digests prod was rolled back from."""
    path = repo / "apps/shortly/retired-digests.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    items = "".join(f"  - {d}  # service 1.12.2, rolled back in #1\n" for d in digests)
    path.write_text(text if text is not None else f"retired:\n{items}")


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _post(repo: Path, sha: str, creator: str, state: str) -> None:
    """A deploy/shortly-staging status on sha, newest first as the statuses API lists them."""
    path = repo.parent / "statuses" / sha
    older = path.read_text() if path.exists() else ""
    path.write_text(f"deploy/shortly-staging\t{creator}\t{state}\n{older}")


def _ran_healthy(repo: Path, sha: str) -> None:
    """What the staging-status CronJob posts once shortly-staging is Synced and Healthy."""
    _post(repo, sha, POSTER, "success")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main, with staging and prod on OLD; outside it, a fake gh and the statuses it serves."""
    (tmp_path / "statuses").mkdir()
    (tmp_path / "bin").mkdir()
    gh = tmp_path / "bin/gh"  # gh api --paginate repos/<repo>/commits/<sha>/statuses --jq ...
    gh.write_text(
        '#!/bin/sh\n[ -e "$STATUSES/FAIL" ] && { echo "HTTP 401: Bad credentials" >&2; exit 1; }\n'
        'sha=$(echo "$3" | cut -d/ -f5)\ncat "$STATUSES/$sha" 2>/dev/null\nexit 0\n'
    )
    gh.chmod(0o755)
    tmp_path = tmp_path / "repo"
    tmp_path.mkdir()
    _git(tmp_path, "init", "-q", "-b", "main")
    _pin(tmp_path, "staging", OLD)
    _pin(tmp_path, "prod", OLD)
    _commit(tmp_path, "both on OLD")
    return tmp_path


def _pull_request(
    repo: Path, refused: bool = False, retired: list[str] | None = None, **pins: str
) -> str:
    """The PR's merge commit, as CI checks it out; returns the script's output.

    retired, when given, is the retired-digests list the PR leaves (None leaves it alone).
    """
    _git(repo, "switch", "-q", "-c", "pr")
    if retired is not None:
        _retired(repo, *retired)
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
        ["uv", "run", "--script", str(SCRIPT)],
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


def test_a_success_status_someone_else_posted_is_refused_naming_who_may_post(repo: Path) -> None:
    """Anyone who can write statuses can post the context; only the App's counts (PT-290)."""
    _pin(repo, "staging", NEW)
    _post(repo, _commit(repo, "staging on NEW"), "mallory", "success")
    out = _pull_request(repo, refused=True, prod=NEW)
    assert f"no deploy/shortly-staging status from {POSTER} on its pin commit" in out


def test_a_success_status_the_owner_posted_is_refused(repo: Path) -> None:
    """The owner's login posted until the App proved itself on a real prod pin (#904)."""
    _pin(repo, "staging", NEW)
    _post(repo, _commit(repo, "staging on NEW"), OWNER, "success")
    out = _pull_request(repo, refused=True, prod=NEW)
    assert f"no deploy/shortly-staging status from {POSTER} on its pin commit" in out


def test_the_apps_newest_status_failing_is_refused(repo: Path) -> None:
    """A success the App later withdrew with a failure does not count."""
    _pin(repo, "staging", NEW)
    pin = _commit(repo, "staging on NEW")
    _post(repo, pin, POSTER, "success")
    _post(repo, pin, POSTER, "failure")
    assert "has not run Synced and Healthy" in _pull_request(repo, refused=True, prod=NEW)


def test_a_failure_someone_else_posted_on_top_is_ignored(repo: Path) -> None:
    """Only the App's statuses decide, so another login can't block a good pin either."""
    _pin(repo, "staging", NEW)
    pin = _commit(repo, "staging on NEW")
    _post(repo, pin, POSTER, "success")
    _post(repo, pin, "mallory", "failure")
    assert _pull_request(repo, prod=NEW) == ""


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


def _rolled_back_from_new(repo: Path) -> None:
    """main: staging and prod ran NEW, prod went back to OLD, and NEW is on the retired list."""
    _pin(repo, "staging", NEW)
    _ran_healthy(repo, _commit(repo, "staging on NEW"))
    _pin(repo, "prod", NEW)
    _commit(repo, "prod on NEW")
    _pin(repo, "prod", OLD)
    _retired(repo, NEW)
    _commit(repo, "prod rolled back from NEW, which is retired")


def test_prod_to_a_retired_digest_is_refused_even_though_it_ran_before(repo: Path) -> None:
    _rolled_back_from_new(repo)
    out = _pull_request(repo, refused=True, prod=NEW)
    assert "apps/shortly/retired-digests.yaml" in out
    assert "rolled back" in out


def test_prod_to_a_retired_digest_the_pull_request_removes_from_the_list_passes(
    repo: Path,
) -> None:
    _rolled_back_from_new(repo)
    assert _pull_request(repo, retired=[], prod=NEW) == ""


def test_a_rollback_that_retires_the_digest_in_the_same_pull_request_passes(repo: Path) -> None:
    _pin(repo, "staging", NEW)
    _commit(repo, "staging on NEW")
    _pin(repo, "prod", NEW)
    _commit(repo, "prod on NEW")
    assert _pull_request(repo, retired=[NEW], prod=OLD) == ""
    assert not list((repo.parent / "statuses").iterdir())


@pytest.mark.parametrize("text", ["retired:\n", "retired: []\n", "other: 1\n"])
def test_a_list_with_no_entries_retires_nothing(repo: Path, text: str) -> None:
    _pin(repo, "staging", NEW)
    _commit(repo, "staging on NEW")
    _pin(repo, "prod", NEW)
    _commit(repo, "prod on NEW")
    _pin(repo, "prod", OLD)
    _retired(repo, text=text)
    _commit(repo, "prod back on OLD, an empty list")
    assert _pull_request(repo, prod=NEW) == ""
