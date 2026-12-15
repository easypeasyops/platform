"""The bootstrap check (PT-286; docs/RUNBOOK.md, Platform bootstrap drift).

scripts/cluster.sh applies the Application platform-bootstrap at `up` and nothing applies
it again, so a merge that changes deploy/argocd/platform-bootstrap.yaml or cluster.sh's
root parameters reaches the cluster only at the next `up`. This compares the live
Application with what git says (expected.json, beside this file, which
scripts/gen_bootstrap_expected.py writes from them) and exits 1, naming each difference and
the fix, when they differ. A failed run is servicemonitor's CronJob problem
(monitoring/bootstrap-check) in /api/problems, and the stack's KubeJobFailed.

What cluster.sh sets per cluster (the revision, the node's architecture, the components)
may be anything; what git fixes must match: the spec but those, the repo URL, the
parameters cluster.sh always passes and those of them whose value git fixes, and no
parameter cluster.sh no longer passes.

Runs in the cluster (the CronJob beside this file), with the standard library only.
"""

import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

API = "https://kubernetes.default.svc"
APP = "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications/platform-bootstrap"
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
EXPECTED = Path(__file__).with_name("expected.json")
REACH_WITHIN = 300  # seconds: a run on wake may start before the cluster's DNS is back
FIX = "run scripts/cluster.sh up (docs/RUNBOOK.md, Platform bootstrap drift)"


def differences(live: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    """How the live Application differs from git's, one line each; [] when it doesn't."""
    spec = json.loads(json.dumps(live.get("spec", {})))
    source = spec.get("source", {})
    revision = source.pop("targetRevision", None)
    values = source.get("helm", {}).pop("valuesObject", {}) or {}
    found = [
        f"spec.{key}: live {spec.get(key)!r}, git {expected['spec'].get(key)!r}"
        for key in sorted(set(spec) | set(expected["spec"]))
        if spec.get(key) != expected["spec"].get(key)
    ]
    # valuesObject's revision and repoURL: what platform() in scripts/cluster.sh sets.
    url = values.get("repoURL")
    if url != expected["repoURL"]:
        found.append(f"valuesObject.repoURL: live {url!r}, git {expected['repoURL']!r}")
    if values.get("revision") != revision:
        found.append(f"valuesObject.revision: {values.get('revision')!r}, not {revision!r}")
    params = {p.get("name"): p.get("value") for p in values.get("parameters") or []}
    for name, value in expected["required"].items():
        if name not in params:
            found.append(f"parameter {name}: missing")
        elif value is not None and params[name] != value:
            found.append(f"parameter {name}: live {params[name]!r}, git {value!r}")
    if "revision" in params and params["revision"] != revision:
        found.append(f"parameter revision: {params['revision']!r}, not the source's {revision!r}")
    found += [
        f"parameter {name}: cluster.sh no longer passes it"
        for name in sorted(set(params) - set(expected["required"]) - set(expected["optional"]))
    ]
    return found


def read_live() -> dict[str, Any]:
    """The live Application, waiting up to REACH_WITHIN for the API server to answer."""
    token = Path(f"{SA}/token").read_text()
    request = urllib.request.Request(  # noqa: S310 (the API server's fixed https URL)
        API + APP, headers={"Authorization": f"Bearer {token}"}
    )
    context = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    deadline = time.monotonic() + REACH_WITHIN
    while True:
        try:
            with urllib.request.urlopen(request, timeout=30, context=context) as response:  # noqa: S310
                live: dict[str, Any] = json.load(response)
                return live
        except urllib.error.HTTPError:
            raise  # an answer: a 404 or 403 is the finding, not a wait
        except OSError as e:
            if time.monotonic() > deadline:
                raise
            print(f"the API server didn't answer ({e}); again in 10 s", flush=True)
            time.sleep(10)


def main() -> int:
    found = differences(read_live(), json.loads(EXPECTED.read_text()))
    if not found:
        print("platform-bootstrap is what git says")
        return 0
    print(f"platform-bootstrap differs from git ({len(found)}): {FIX}")
    for line in found:
        print(f"  {line}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
