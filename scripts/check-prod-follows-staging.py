#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Check that prod names only a service chart digest staging has had on main and ran healthy.

    scripts/check-prod-follows-staging.py   # from the repo root, with full git history and gh

For each apps/<app>/envs/prod.yaml whose chart digest this change sets: the digest must be
in the git history of apps/<app>/envs/staging.yaml before the change, so a PR that moves
staging and prod at once is refused (pin staging, merge, then prod), and prod can still go
back to a chart staging ran before (PT-175). In a pull request CI checks out a merge commit,
whose first parent is main as it was; on main itself the change is already in, so nothing is new.

Being on main doesn't mean it ran (PT-189): a chart new to prod also needs the commit status
`deploy/<app>-staging: success` on a commit that pinned it in staging's file, which
the cluster's staging-status CronJob posts once <app>-staging is Synced and Healthy on it
(RUNBOOK, Staging's deploy status). Only a status its poster posted counts (PT-290): the GitHub App
`stagingStatus.app` in platform.yaml names, as `<app>[bot]`. Anyone
else who can write statuses could post the same context. A digest prod has had on main
needs no status: a rollback is never held up.

Unless prod was rolled back from it (PT-314): apps/<app>/retired-digests.yaml lists the chart
digests a prod rollback left, and a prod pin to one is refused while the list, as the change
leaves it, still names it. Removing it from the list in the same PR is the owner saying it
was fixed. A digest is listed by the rollback that leaves it (/platform-rollback).

The image digest is the app's: its repo checks it the same way (links:
apps/shortly/tests/test_gitops.py, test_prod_runs_only_what_staging_ran).

Each finding is a GitHub error, and the exit is 1.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

# Out of CI, gh fills in {owner}/{repo} from this checkout's remote (PT-279).
REPO = os.environ.get("GITHUB_REPOSITORY", "{owner}/{repo}")
CONFIG = yaml.safe_load((Path(__file__).resolve().parent.parent / "platform.yaml").read_text())
# Who may post deploy/<app>-staging (PT-290): the App alone, proven on a real prod pin (#904).
POSTERS = {f"{CONFIG['stagingStatus']['app']}[bot]"}
DIGEST = re.compile(r"^  digest: (sha256:[0-9a-f]{64})", re.M)  # chart.digest


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def digest(text: str) -> str | None:
    found = DIGEST.search(text)
    return found[1] if found else None


def retired(app_dir: Path) -> set[str]:
    """The chart digests apps/<app>/retired-digests.yaml lists (`retired:`), none if absent."""
    path = app_dir / "retired-digests.yaml"
    listed = yaml.safe_load(path.read_text()) if path.exists() else None
    return set((listed or {}).get("retired") or [])


def pin_commits(base: str, path: Path, digest: str) -> list[str]:
    """The commits on base that put `digest:` <digest> into path (-S also lists removals)."""
    changed = git("log", "--format=%H", "-S", f"digest: {digest}", base, "--", str(path))
    pins = []
    for sha in changed.split():
        shown = subprocess.run(["git", "show", f"{sha}:{path}"], capture_output=True, text=True)
        if shown.returncode == 0 and f"digest: {digest}" in shown.stdout:
            pins.append(sha)
    return pins


def ran_healthy(sha: str, app: str) -> bool:
    """Whether sha's newest deploy/<app>-staging status from a poster in POSTERS is success."""
    statuses = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{REPO}/commits/{sha}/statuses",
         "--jq", '.[] | [.context, .creator.login, .state] | @tsv'],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()  # fmt: skip
    for line in statuses:  # newest first
        context, creator, state = line.split("\t")
        if context == f"deploy/{app}-staging" and creator in POSTERS:
            return state == "success"
    return False


def problems() -> list[str]:
    if git("rev-parse", "--is-shallow-repository").strip() == "true":
        return ["needs the full git history (actions/checkout fetch-depth: 0)"]
    merge = len(git("rev-list", "--parents", "-n", "1", "HEAD").split()) == 3
    base = "HEAD^1" if merge else "HEAD"
    found = []
    for prod_file in sorted(Path("apps").glob("*/envs/prod.yaml")):
        prod = digest(prod_file.read_text())
        try:
            before = digest(git("show", f"{base}:{prod_file}"))
        except subprocess.CalledProcessError:
            before = None  # a new prod environment
        if prod is None or prod == before:
            continue
        app_dir = prod_file.parent.parent
        if prod in retired(app_dir):
            found.append(
                f"{prod_file} sets chart {prod}, which {app_dir}/retired-digests.yaml retires:"
                " prod was rolled back from it. Once it is fixed, remove it from that list in"
                " this PR"
            )
            continue
        staging_file = prod_file.with_name("staging.yaml")
        history = git("log", "-p", "--format=", base, "--", str(staging_file))
        if f"digest: {prod}" not in history:
            now = digest(staging_file.read_text()) if staging_file.exists() else None
            found.append(
                f"{prod_file} sets chart {prod}, which {staging_file} has not had on main"
                f" (it has {now or 'no chart digest'}): pin staging first, merge, then prod"
            )
            continue
        if f"digest: {prod}" in git("log", "-p", "--format=", base, "--", str(prod_file)):
            continue  # prod ran it before: a rollback
        app = app_dir.name
        pins = pin_commits(base, staging_file, prod)
        try:
            ran = any(ran_healthy(sha, app) for sha in pins)
        except subprocess.CalledProcessError as error:
            reason = " ".join(error.stderr.split())  # one line: an ::error:: ends at a newline
            found.append(f"{prod_file}: can't read the pin commits' statuses: {reason}")
            continue
        if not ran:
            found.append(
                f"{prod_file} sets chart {prod}, which {app}-staging has not run Synced and"
                f" Healthy: no deploy/{app}-staging status from {' or '.join(sorted(POSTERS))}"
                f" on its pin commit"
                f" {', '.join(sha[:7] for sha in pins)}. Wait for the cluster's staging-status"
                " CronJob to post it (RUNBOOK, Staging's deploy status), then rerun this check"
            )
    return found


def main() -> int:
    found = problems()
    for problem in found:
        print(f"::error::{problem}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
