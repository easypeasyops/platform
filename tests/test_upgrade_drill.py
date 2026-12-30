"""scripts/upgrade-drill.sh's steps and verdict (PT-338).

Nothing here reaches a cluster or the network: kubectl, curl, date and sleep are fakes on PATH
(kubectl's config is a file that doesn't exist), as in tests/test_node_drill.py, whose probe
scripting this reuses: the fake curl answers the n-th probe with the n-th code of the test's
list (the last one from then on), the fake date reads the probe count as the clock, and the
fake sleep that isn't the probe's own waits until the whole list has been probed.

The script finds scripts/platform-status.py from its own location, so it runs from a copy in
tmp_path, with a fake platform-status.py beside it that fails its first N calls.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHA = "0123456789abcdef" * 2 + "01234567"
FROM = "oldrev-from"
CONTEXT = "fake-ctx"
OLD_SHA = "f" * 40
ARCH: dict[str, object] = {"name": "arch", "value": "arm64"}
MONITORING: dict[str, object] = {"name": "components.monitoring", "value": "true"}
ORG: dict[str, object] = {"name": "org", "value": "1234", "forceString": True}


def _bootstrap(parameters: list[dict[str, object]]) -> str:
    """The platform-bootstrap Application as cluster.sh's root_params leaves it."""
    return json.dumps(
        {
            "spec": {
                "source": {
                    "targetRevision": OLD_SHA,
                    "helm": {"valuesObject": {"revision": OLD_SHA, "parameters": parameters}},
                }
            }
        }
    )


BOOTSTRAP = _bootstrap([ARCH, {"name": "revision", "value": OLD_SHA}, MONITORING, ORG])

KUBECTL = rf"""#!/usr/bin/env bash
d=$(dirname "$0")/..
echo "$*" >>"$d/kubectl-calls"
case "$*" in
  "config current-context") echo {CONTEXT} ;;
  *"get gateway front-door"*) echo 192.0.2.1 ;;
  *"get httproute"*) echo staging.example ;;
  *"get application platform-bootstrap -o json") cat "$d/bootstrap.json" ;;
  *"get application platform-bootstrap"*) echo {FROM} ;;
  *"patch application platform-bootstrap"*) ;;
  *"get pods"*) echo "a pod" ;;
  *) echo "fake kubectl: unhandled: $*" >&2; exit 1 ;;
esac
"""

# Only the probe's own request has `-m 2`; the check before the move answers what `ready` says.
CURL = r"""#!/usr/bin/env bash
d=$(dirname "$0")/..
[[ "$*" == *" -m 2 "* ]] || { printf %s "$(cat "$d/ready" 2>/dev/null || echo 200)"; exit 0; }
read -ra codes <"$d/codes"
n=$(cat "$d/count" 2>/dev/null || echo 0)
i=$n
((i < ${#codes[@]})) || i=$((${#codes[@]} - 1))
echo $((n + 1)) >"$d/count.$$" && mv "$d/count.$$" "$d/count"
printf %s "${codes[$i]}"
"""

DATE = r"""#!/usr/bin/env bash
echo $((1800000000 + $(cat "$(dirname "$0")/../count" 2>/dev/null || echo 0)))
"""

SLEEP = r"""#!/usr/bin/env bash
d=$(dirname "$0")/..
[[ "$1" == 1 ]] && exec /bin/sleep 0.005
need=$(wc -w <"$d/codes")
for _ in $(seq 500); do
  (($(cat "$d/count" 2>/dev/null || echo 0) >= need)) && exit 0
  /bin/sleep 0.02
done
"""

# Fails its first `status-failures` calls (a file), then succeeds; records args and context.
PLATFORM_STATUS = r"""#!/usr/bin/env bash
d=$(dirname "$0")/..
echo "$*|${KUBE_CONTEXT-unset}" >>"$d/status-calls"
n=$(wc -l <"$d/status-calls" | tr -d ' ')
if (($n <= $(cat "$d/status-failures"))); then
  echo "not ready (call $n)"
  exit 1
fi
echo "all Applications on $1"
"""


def _answers(*runs: tuple[int, str]) -> list[str]:
    """(how many probes, the code they get); a failed probe alternates 000 and 503."""
    codes: list[str] = []
    for count, code in runs:
        codes += [code if code != "fail" else ("000", "503")[len(codes) % 2]] * count
    return codes


def _stretch(failed: int) -> list[tuple[int, str]]:
    return [(3, "200")] + [(1, "fail")] * failed + [(4, "200")]


def _drill(
    tmp_path: Path,
    codes: list[str],
    *,
    arg: str = SHA,
    status_failures: int = 0,
    ready: str = "200",
    bootstrap: str = BOOTSTRAP,
    **env: str,
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    """The script against the fakes. Returns the run, the kubectl calls and the
    platform-status calls (`<args>|<KUBE_CONTEXT>`)."""
    bin_ = tmp_path / "bin"
    bin_.mkdir(parents=True)
    for name, text in {
        "kubectl": KUBECTL,
        "curl": CURL,
        "date": DATE,
        "sleep": SLEEP,
    }.items():
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    lib = tmp_path / "scripts" / "lib"
    lib.mkdir(parents=True)
    script = tmp_path / "scripts" / "upgrade-drill.sh"
    shutil.copy2(ROOT / "scripts/upgrade-drill.sh", script)
    for name in ("e2e-checks.sh", "platform-config.sh"):
        shutil.copy2(ROOT / "scripts/lib" / name, lib / name)
    status = tmp_path / "scripts" / "platform-status.py"
    status.write_text(PLATFORM_STATUS)
    status.chmod(0o755)
    (tmp_path / "status-failures").write_text(str(status_failures))
    (tmp_path / "ready").write_text(ready)
    (tmp_path / "bootstrap.json").write_text(bootstrap)
    (tmp_path / "codes").write_text(" ".join(codes))
    run = subprocess.run(
        [script, arg],
        env={
            **os.environ,
            "PATH": f"{bin_}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    def lines(name: str) -> list[str]:
        file = tmp_path / name
        return file.read_text().splitlines() if file.exists() else []

    return run, lines("kubectl-calls"), lines("status-calls")


def test_a_short_outage_and_a_platform_that_settles_pass(tmp_path: Path) -> None:
    run, _, status = _drill(tmp_path, _answers(*_stretch(11)), status_failures=2)
    assert run.returncode == 0, run.stderr + run.stdout
    (ok,) = [ln for ln in run.stdout.splitlines() if ln.startswith("ok   upgrade drill:")]
    assert f"upgrade drill: {FROM} to {SHA[:7]} in " in ok
    assert "longest outage 11s (at most 30s)" in ok
    assert status == [f"{SHA}|{CONTEXT}"] * 3


def test_the_move_patches_the_bootstrap_applications_revision_everywhere_it_is_set(
    tmp_path: Path,
) -> None:
    """The Application's own revision, the chart value, and the `revision` entry of the
    parameters list (a merge patch replaces the list whole, so every other entry is kept)."""
    run, calls, _ = _drill(tmp_path, _answers(*_stretch(11)))
    assert run.returncode == 0, run.stderr + run.stdout
    (patch,) = [c for c in calls if "patch application platform-bootstrap" in c]
    assert patch.startswith("-n argocd patch application platform-bootstrap --type merge -p ")
    body = json.loads(patch.split(" -p ", 1)[1])
    assert body == {
        "spec": {
            "source": {
                "targetRevision": SHA,
                "helm": {
                    "valuesObject": {
                        "revision": SHA,
                        "parameters": [ARCH, {"name": "revision", "value": SHA}, MONITORING, ORG],
                    }
                },
            }
        }
    }


def test_a_bootstrap_without_a_revision_parameter_fails_before_patching(tmp_path: Path) -> None:
    run, calls, _ = _drill(
        tmp_path, _answers(*_stretch(0)), bootstrap=_bootstrap([ARCH, MONITORING, ORG])
    )
    assert run.returncode == 1
    assert "no revision parameter" in run.stderr
    assert not [c for c in calls if " patch " in f" {c} "]


def test_a_stretch_over_the_limit_fails_and_the_limit_is_configurable(tmp_path: Path) -> None:
    run, _, _ = _drill(tmp_path / "default", _answers(*_stretch(51)))
    assert run.returncode == 1
    assert "FAIL: " in run.stderr
    assert "unanswered for 51s in one stretch (at most 30s)" in run.stderr

    run, _, _ = _drill(tmp_path / "set", _answers(*_stretch(11)), UPGRADE_DRILL_MAX_OUTAGE="5")
    assert run.returncode == 1
    assert "unanswered for 11s in one stretch (at most 5s)" in run.stderr


def test_a_platform_that_never_settles_fails_with_its_last_status(tmp_path: Path) -> None:
    run, _, status = _drill(
        tmp_path, _answers(*_stretch(0)), status_failures=10**6, UPGRADE_DRILL_WAIT="3"
    )
    assert run.returncode == 1
    assert f"isn't on {SHA[:7]}, Synced and Healthy" in run.stderr
    assert f"not ready (call {len(status)})" in run.stdout


def test_an_argument_that_is_not_a_full_sha_fails_before_any_kubectl_call(tmp_path: Path) -> None:
    run, calls, status = _drill(tmp_path, _answers(*_stretch(0)), arg="main")
    assert run.returncode == 1
    assert "not a full commit SHA: main" in run.stderr
    assert calls == []
    assert status == []


def test_a_front_door_that_is_not_ready_fails_before_the_move(tmp_path: Path) -> None:
    run, calls, status = _drill(tmp_path, [], ready="503", UPGRADE_DRILL_READY="1")
    assert run.returncode == 1
    assert "answers 503 before the upgrade" in run.stderr
    assert not [c for c in calls if " patch " in f" {c} "]
    assert status == []
# PT-378 demo, never merge
