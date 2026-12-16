#!/usr/bin/env python3
"""Check that a pull request changing the service chart says what changed (PT-310).

    python3 scripts/check-chart-changelog.py   # from the repo root, on a PR's merge commit

charts/service/CHANGELOG.md is how an app learns what a chart release changes. A pull request
that changes charts/service/templates/, values.yaml or values.schema.json must add a line to
it, under `## Unreleased` or a version heading main's CHANGELOG doesn't have yet. A change
with nothing to tell apps says so: a `CHANGELOG: none` line in the PR description, or the
label `changelog-none`. In a pull request CI checks out a merge commit, whose first parent is
main as it was; anything but a pull request (GITHUB_EVENT_NAME) is not checked.

Reads PR_BODY (the description) and PR_LABELS (label names, one per line). A finding is a
GitHub error, and the exit is 1. It doesn't check the line's wording or the version bump.
"""

import os
import re
import subprocess
import sys

CHART = "charts/service/"
CHANGELOG = CHART + "CHANGELOG.md"
LABEL = "changelog-none"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def needs_a_line(path: str) -> bool:
    return path.startswith(CHART + "templates/") or path in (
        CHART + "values.yaml",
        CHART + "values.schema.json",
    )


def opted_out() -> bool:
    body = os.environ.get("PR_BODY", "")
    labels = os.environ.get("PR_LABELS", "").split("\n")
    return LABEL in labels or bool(re.search(r"(?im)^\s*changelog:\s*none\b", body))


def says_what_changed() -> bool:
    """CHANGELOG.md gains a line under `## Unreleased` or a heading main doesn't have."""
    try:
        released = {
            line
            for line in git("show", f"HEAD^1:{CHANGELOG}").splitlines()
            if line.startswith("## ")
        }
    except subprocess.CalledProcessError:
        released = set()
    lines = git("show", f"HEAD:{CHANGELOG}").splitlines()
    diff = git("diff", "-U0", "HEAD^1", "HEAD", "--", CHANGELOG)
    for hunk in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        start, count = int(hunk[1]), int(hunk[2] or 1)
        for number in range(start, start + count):
            line = lines[number - 1]
            if not line.strip() or line.startswith("#"):
                continue
            heading = next((h for h in reversed(lines[: number - 1]) if h.startswith("## ")), None)
            if heading and (heading.lower() == "## unreleased" or heading not in released):
                return True
    return False


def main() -> int:
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        print("Not a pull request: nothing to check.")
        return 0
    changed = [
        p for p in git("diff", "--name-only", "HEAD^1", "HEAD").splitlines() if needs_a_line(p)
    ]
    if not changed:
        print("No change to the chart's templates or values.")
        return 0
    if opted_out():
        print(f"Opted out (`CHANGELOG: none` or the {LABEL} label): {', '.join(changed)}")
        return 0
    if says_what_changed():
        print(f"{CHANGELOG} says what changed.")
        return 0
    print(
        f"::error file={CHANGELOG}::{', '.join(changed)} changed, but {CHANGELOG} adds no line "
        "under `## Unreleased` (or the next version's heading). Add one, or, with nothing to "
        f"tell apps, put `CHANGELOG: none` in the PR description or add the {LABEL} label, "
        "then rerun this job."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
