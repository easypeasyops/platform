#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Check that every canary on the current cluster that should run analysis does.

    uv run --script scripts/check-canary-analysis.py   # scripts/cluster.sh runs it after `up`

The service chart renders a Rollout's analysis steps only where Helm's API list has
monitoring.coreos.com/v1/ServiceMonitor; without it each step is a plain pause
(canary.pauseWithoutAnalysis), and nothing says so. Under Argo CD that list is the
application controller's, which can miss a CRD the API server has (scripts/cluster.sh,
refresh_argocd_api_list). So, where the cluster has ServiceMonitors: for each Application
that renders a chart with values files from a `ref: values` source (the apps'
ApplicationSets), read its values from that repo, layered in order, as Argo CD does; if
canary.enabled and monitoring.enabled are true and it isn't suspended, each Rollout in its
namespace must have an analysis step.
"""

import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import github_raw


def kubectl_json(*args: str) -> Any:
    cmd = ["kubectl", *args, "-o", "json"]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def fetch(repo_url: str, revision: str, path: str) -> dict[str, Any]:
    repo = re.sub(r"\.git$", "", repo_url).removeprefix("https://github.com/")
    url = f"https://raw.githubusercontent.com/{repo}/{revision}/{path}"
    return yaml.safe_load(github_raw.read(url)) or {}


Read = Callable[[str, str, str], dict[str, Any]]  # (repo URL, revision, path) -> its values


def wants_analysis(app: dict[str, Any], read: Read) -> bool | None:
    """True if the app's values ask for canary analysis; None if it isn't an app Application."""
    sources = app["spec"].get("sources") or []
    chart = next((s for s in sources if "helm" in s), None)
    values = next((s for s in sources if s.get("ref") == "values"), None)
    if chart is None or values is None:
        return None
    canary = monitoring = suspended = False
    for path in chart["helm"].get("valueFiles", []):  # later files win, key by key
        doc = read(values["repoURL"], values["targetRevision"], path.removeprefix("$values/"))
        canary = (doc.get("canary") or {}).get("enabled", canary)
        monitoring = (doc.get("monitoring") or {}).get("enabled", monitoring)
        suspended = doc.get("suspended", suspended)
    for p in chart["helm"].get("parameters", []):  # the env file's `enabled: false`
        if p["name"] == "suspended":
            suspended = p["value"] == "true"
    return bool(canary and monitoring and not suspended)


def has_analysis(rollout: dict[str, Any]) -> bool:
    steps = rollout["spec"].get("strategy", {}).get("canary", {}).get("steps", [])
    return any("analysis" in s for s in steps)


def main() -> int:
    crd = ["kubectl", "get", "crd", "servicemonitors.monitoring.coreos.com"]
    if subprocess.run(crd, capture_output=True).returncode != 0:
        print("canary analysis: not checked (no ServiceMonitor CRD: pauses are by design then)")
        return 0
    missing = []
    for app in kubectl_json("-n", "argocd", "get", "applications")["items"]:
        if not wants_analysis(app, fetch):
            continue
        ns, name = app["spec"]["destination"]["namespace"], app["metadata"]["name"]
        for ro in kubectl_json("-n", ns, "get", "rollouts")["items"]:
            if has_analysis(ro):
                print(f"canary analysis: {name}, Rollout {ns}/{ro['metadata']['name']} ok")
            else:
                missing.append(f"{name}: Rollout {ns}/{ro['metadata']['name']}")
    if missing:
        print(
            "FAIL: canary and monitoring on, but no analysis step: Argo CD rendered the chart"
            " without the ServiceMonitor kind (RUNBOOK, A canary with no analysis):",
            *missing,
            sep="\n  ",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
