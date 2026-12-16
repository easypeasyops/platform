#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""The apps a platform PR touches, as kind e2e entries for ci.yml's touched-apps-e2e (PT-289).

    git diff --name-only HEAD^1 HEAD | scripts/app-e2e-apps.py   # the apps those paths touch
    scripts/app-e2e-apps.py --all                                # every app (a manual run)

An app is touched when a changed path is under apps/<app>/. It prints a JSON list, one
entry per touched app, and a line on stderr for each it skips, with the reason. Each entry
runs reusable-kind-e2e.yml:
  - env: staging, else the app's one other environment; never prod (its values aren't run
    on a CI runner: staging is where a pin moves first);
  - app-repository and app-ref: the env file's values.repoURL and revision, as Argo CD reads
    them; for an app whose values are in this repo, THIS_REF (the PR's head commit);
  - context: its image's build context, the values files' folder before /deploy/
    (apps/<app> in an app's repo, tools/<app> here);
  - chart: the service chart the env file pins, by digest.
GITHUB_REPOSITORY (owner/name) and THIS_REF come from the environment, as Actions sets them.
"""

import json
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Apps this e2e can't run, and why. Each is still checked by `apps` (check-apps.py).
SKIP = {
    "dbcanary": "dbcanary-e2e runs it, with its database and the bucket",
    "shortly": "its database archives to the backup bucket, which this e2e runs without "
    "(BACKUPS=0), and kind-e2e.sh doesn't turn backups off; links' own kind e2e runs it",
}


def entry(app: str, repository: str, this_ref: str) -> dict[str, str] | None:
    envs = sorted(p.stem for p in (ROOT / "apps" / app / "envs").glob("*.yaml"))
    env = "staging" if "staging" in envs else next((e for e in envs if e != "prod"), None)
    if env is None:
        print(f"skip {app}: no environment but prod, or the change removes it", file=sys.stderr)
        return None
    pin = yaml.safe_load((ROOT / "apps" / app / "envs" / f"{env}.yaml").read_text())
    repo = pin["values"]["repoURL"].removeprefix("https://github.com/").removesuffix(".git")
    owner = repository.split("/")[0]
    return {
        "app": app,
        "env": env,
        "app-repository": repo,
        "app-ref": this_ref if repo == repository else pin["values"]["revision"],
        "context": pin["values"]["files"][0].split("/deploy/")[0],
        "chart": f"oci://ghcr.io/{owner}/charts/service@{pin['chart']['digest']}",
    }


def main() -> None:
    repository, this_ref = os.environ["GITHUB_REPOSITORY"], os.environ["THIS_REF"]
    if sys.argv[1:] == ["--all"]:
        apps = sorted(p.name for p in (ROOT / "apps").iterdir() if p.is_dir())
    else:
        parts = (line.strip().split("/") for line in sys.stdin)
        apps = sorted({p[1] for p in parts if len(p) > 2 and p[0] == "apps"})
    entries = []
    for app in apps:
        if app in SKIP:
            print(f"skip {app}: {SKIP[app]}", file=sys.stderr)
        elif e := entry(app, repository, this_ref):
            entries.append(e)
    print(json.dumps(entries, separators=(",", ":")))


if __name__ == "__main__":
    main()
