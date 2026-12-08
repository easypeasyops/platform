#!/usr/bin/env python3
"""Check that prod names only a service chart digest that staging has had on main (PT-175).

    scripts/check-prod-follows-staging.py   # from the repo root, with full git history

For each apps/<app>/envs/prod.yaml whose chart digest this change sets: the digest must be
in the git history of apps/<app>/envs/staging.yaml before the change, so a PR that moves
staging and prod at once is refused (pin staging, merge, then prod), and prod can still go
back to a chart staging ran before. In a pull request CI checks out a merge commit, whose
first parent is main as it was; on main itself the change is already in, so nothing is new.

The image digest is the app's: its repo checks it the same way (links:
apps/shortly/tests/test_gitops.py, test_prod_runs_only_what_staging_ran).

For now each finding is a GitHub warning and the exit is 0; refusing (an error, exit 1) is
the next PR, once no open prod PR would turn red.
"""

import re
import subprocess
import sys
from pathlib import Path

DIGEST = re.compile(r"^  digest: (sha256:[0-9a-f]{64})", re.M)  # chart.digest


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def digest(text: str) -> str | None:
    found = DIGEST.search(text)
    return found[1] if found else None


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
        staging_file = prod_file.with_name("staging.yaml")
        history = git("log", "-p", "--format=", base, "--", str(staging_file))
        if f"digest: {prod}" in history:
            continue
        now = digest(staging_file.read_text()) if staging_file.exists() else None
        found.append(
            f"{prod_file} sets chart {prod}, which {staging_file} has not had on main"
            f" (it has {now or 'no chart digest'}): pin staging first, merge, then prod"
        )
    return found


def main() -> int:
    for problem in problems():
        print(f"::warning::{problem}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
