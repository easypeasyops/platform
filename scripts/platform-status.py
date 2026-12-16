#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Does the cluster run a platform commit yet? Reads Argo CD's Applications, read only (PT-312):

    scripts/platform-status.py <commit>

Every Application with a source from this repo must have synced that source at <commit> or a
later commit of it (main moves while you wait), and be Synced and Healthy. Prints each one
that isn't and exits 1; exits 0 once all are, so `until scripts/platform-status.py <sha>; do
sleep 30; done` waits for a merge. A revision this clone doesn't have is fetched from origin
once. KUBE_CONTEXT picks the cluster (default: platform.yaml's cluster.context). For an app
environment's deploy (its pods, its chart), use app-status.sh.
"""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
REPO = f"github.com/{CONFIG['github']['org']}/{CONFIG['github']['repo']}"


def _ours(url: str) -> bool:
    return url.removesuffix("/").removesuffix(".git").split("://")[-1] == REPO


def _sources(app: dict[str, Any]) -> list[dict[str, Any]]:
    return app["spec"].get("sources") or [app["spec"].get("source", {})]


def from_here(app: dict[str, Any]) -> bool:
    return any(_ours(s.get("repoURL", "")) for s in _sources(app))


def lagging(apps: list[dict[str, Any]], at_or_after: Callable[[str], bool]) -> dict[str, str]:
    """Each Application from this repo that doesn't run the commit yet, with why."""
    out = {}
    for app in filter(from_here, apps):
        sources, status = _sources(app), app.get("status", {})
        sync = status.get("sync", {})
        revisions = sync.get("revisions") or [sync.get("revision", "")]
        why = [
            f"source {i} at {(revisions[i] if i < len(revisions) else '') or 'nothing'}"
            for i, s in enumerate(sources)
            if _ours(s.get("repoURL", ""))
            and not (i < len(revisions) and revisions[i] and at_or_after(revisions[i]))
        ]
        why += [
            f"{k} is {v}"
            for k, v, want in (
                ("sync", sync.get("status"), "Synced"),
                ("health", status.get("health", {}).get("status"), "Healthy"),
            )
            if v != want
        ]
        if why:
            out[app["metadata"]["name"]] = ", ".join(why)
    return out


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} <commit>")
    want = _git("rev-parse", "--verify", "--quiet", f"{sys.argv[1]}^{{commit}}").stdout.strip()
    if not want:
        sys.exit(f"{sys.argv[1]} is no commit here: git fetch origin first")
    fetched = False

    def at_or_after(rev: str) -> bool:
        nonlocal fetched
        if _git("cat-file", "-e", f"{rev}^{{commit}}").returncode and not fetched:
            fetched = True
            _git("fetch", "--quiet", "origin")
        return rev == want or _git("merge-base", "--is-ancestor", want, rev).returncode == 0

    context = os.environ.get("KUBE_CONTEXT") or CONFIG["cluster"]["context"]
    got = subprocess.run(
        ["kubectl", "--context", context, "-n", "argocd", "get", "applications", "-o", "json"],
        capture_output=True,
        text=True,
    )
    if got.returncode:
        sys.exit(f"not done: kubectl failed: {got.stderr.strip()}")
    apps = [a for a in json.loads(got.stdout)["items"] if from_here(a)]
    behind = lagging(apps, at_or_after)
    for name, why in sorted(behind.items()):
        print(f"{name}: {why}")
    short = want[:7]
    if behind:
        print(
            f"not done: {len(behind)} of {len(apps)}"
            f" Applications aren't on {short}, Synced and Healthy yet",
            file=sys.stderr,
        )
        return 1
    print(f"done: all {len(apps)} Applications run {short} or later, Synced and Healthy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
