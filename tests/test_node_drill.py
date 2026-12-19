"""scripts/node-drill.sh's verdict on the probes of shortly's /readyz (PT-301, PT-316).

Nothing here reaches a cluster or the network: kubectl, curl, date and sleep are fakes on PATH
(kubectl's config is a file that doesn't exist). The script runs unmodified, against a probe
the test scripts: the fake curl answers the n-th probe with the n-th code of the test's list
(the last one from then on), the fake date reads the probe count as the clock (so probe n is
logged at second n, whatever the machine does), and the fake sleep that isn't the probe's own
waits until the whole list has been probed, so the drill's steps all happen after it.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

KUBECTL = r"""#!/usr/bin/env bash
d=$(dirname "$0")/..
echo "$*" >>"$d/kubectl-calls"
n() { local v; v=$(cat "$d/$1" 2>/dev/null || echo 0); echo $((v + 1)) >"$d/$1"; echo "$v"; }
ready='{"status":{"conditions":[{"type":"Ready","status":"True"}]}}'
app="get application shortly-staging -o jsonpath={.status.operationState"
case "$*" in
  "get nodes -o json") echo "{\"items\":[$ready,$ready]}" ;;
  *"get clusters.postgresql.cnpg.io -o jsonpath"*) echo shortly-db ;;
  *"get cluster shortly-db -o jsonpath={.status.readyInstances}"*) echo 2 ;;
  *"get cluster shortly-db -o jsonpath={.status.currentPrimary}"*)
    if (($(n primary) < 2)); then echo shortly-db-1; else echo shortly-db-2; fi ;;
  *"get pod shortly-db-1 -o jsonpath={.spec.nodeName}"*) echo node-a ;;
  *"get pod shortly-db-2 -o jsonpath"*) echo True ;;
  *"get pods -l cnpg.io/cluster=shortly-db -o json"*)
    echo '{"items":[{"spec":{"nodeName":"node-a"}},{"spec":{"nodeName":"node-b"}}]}' ;;
  *"get gateway front-door"*) echo 192.0.2.1 ;;
  *"get httproute"*) echo staging.example ;;
  *"get pods -l app.kubernetes.io/name=shortly"*) echo "node-a node-b " ;;
  *"cordon node-a"*) ;;
  "drain node-a"*) echo "node/node-a drained" ;;
  *"$app.startedAt}") echo t0 ;;
  *"$app.startedAt} {.status.operationState.phase}")
    if (($(n sync) < 1)); then echo "t0 Succeeded"; else echo "t1 Succeeded"; fi ;;
  *"application shortly-staging --type merge"*) ;;
  *" logs "*) echo "a log line" ;;
  *) echo "fake kubectl: unhandled: $*" >&2; exit 1 ;;
esac
"""

# Only the probe's own request has `-m 2`; the check before the drill answers 200.
CURL = r"""#!/usr/bin/env bash
d=$(dirname "$0")/..
[[ "$*" == *" -m 2 "* ]] || { printf 200; exit 0; }
read -ra codes <"$d/codes"
n=$(cat "$d/count" 2>/dev/null || echo 0)
i=$n
((i < ${#codes[@]})) || i=$((${#codes[@]} - 1))
# Renamed into place: `>` empties the file first, and a fake date reading it then fails the
# drill's `cordoned=$(date +%s)` under set -e (PT-339, run 50456786977).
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


def _answers(*runs: tuple[int, str]) -> list[str]:
    """(how many probes, the code they get): 200s and the failures between them. A failed
    probe alternates 000 (no answer) and 503, as a drain does."""
    codes: list[str] = []
    for count, code in runs:
        codes += [code if code != "fail" else ("000", "503")[len(codes) % 2]] * count
    return codes


def _stretch(failed: int) -> list[tuple[int, str]]:
    return [(3, "200")] + [(1, "fail")] * failed + [(4, "200")]


def _drill(
    tmp_path: Path, codes: list[str], **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """scripts/node-drill.sh against the fakes; the probes get `codes`. Returns the run and
    the kubectl calls made."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, text in {
        "kubectl": KUBECTL,
        "curl": CURL,
        "date": DATE,
        "sleep": SLEEP,
    }.items():
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    (tmp_path / "codes").write_text(" ".join(codes))
    run = subprocess.run(
        [ROOT / "scripts/node-drill.sh"],
        env={
            **os.environ,
            "PATH": f"{bin_}:{os.environ['PATH']}",
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    calls = tmp_path / "kubectl-calls"
    return run, calls.read_text().splitlines() if calls.exists() else []


def _isolated(failed: int, times: int) -> list[tuple[int, str]]:
    return [(2, "200"), *([(1, "fail")] * failed + [(2, "200")]) * times, (4, "200")]


@pytest.mark.parametrize(
    ("runs", "longest", "failed"),
    [
        (_stretch(11), 11, 11),
        (_isolated(3, 5), 3, 15),  # five 3 s failures: 15 s in all
        (_isolated(10, 4), 10, 40),  # four 10 s ones: 40 s in all, more than the limit
    ],
    ids=["one short stretch", "five isolated failures", "several stretches over the limit in sum"],
)
def test_only_the_longest_outage_counts(
    tmp_path: Path, runs: list[tuple[int, str]], longest: int, failed: int
) -> None:
    """PT-316: the limit is seconds without an answer in one stretch (a switchover's few
    seconds), not how many probes failed over the whole drill."""
    run, _ = _drill(tmp_path, _answers(*runs))
    assert run.returncode == 0, run.stderr + run.stdout
    assert f"longest outage: {longest}s (at most 30s)" in run.stdout
    assert re.search(rf"probes: \d+, failed: {failed} \(", run.stdout)
    (ok,) = [ln for ln in run.stdout.splitlines() if ln.startswith("ok   node drill:")]
    assert f"longest outage {longest}s" in ok
    assert "at most 20" not in ok


def test_a_stretch_over_the_limit_fails_naming_its_length(tmp_path: Path) -> None:
    run, _ = _drill(tmp_path, _answers(*_stretch(51)))
    assert run.returncode == 1
    assert "longest outage: 51s (at most 30s)" in run.stdout
    assert "FAIL: " in run.stderr
    assert "unanswered for 51s in one stretch (at most 30s)" in run.stderr


def test_the_limit_is_node_drill_max_outage(tmp_path: Path) -> None:
    run, _ = _drill(tmp_path, _answers(*_stretch(11)), NODE_DRILL_MAX_OUTAGE="5")
    assert run.returncode == 1
    assert "unanswered for 11s in one stretch (at most 5s)" in run.stderr


def _logs(calls: list[str]) -> tuple[list[str], list[str]]:
    operator = [
        c
        for c in calls
        if c.startswith("-n cnpg-system logs deploy/cloudnative-pg") and "--since=" in c
    ]
    old_primary = [
        c
        for c in calls
        if c.startswith("-n shortly-staging logs shortly-db-1 -c postgres") and "--previous" in c
    ]
    return operator, old_primary


def test_a_failed_drill_prints_the_operators_and_the_old_primarys_logs(tmp_path: Path) -> None:
    """PT-316: what CloudNativePG did in the window, and why the old primary stopped, are
    gone with the cluster; the failure prints them."""
    run, calls = _drill(tmp_path, _answers(*_stretch(51)))
    assert run.returncode == 1
    operator, old_primary = _logs(calls)
    assert operator, calls
    assert old_primary, calls


def test_a_passing_drill_prints_no_logs(tmp_path: Path) -> None:
    run, calls = _drill(tmp_path, _answers(*_stretch(11)))
    assert run.returncode == 0, run.stderr + run.stdout
    assert not [c for c in calls if " logs " in f" {c} "]
