"""scripts/node-drill.sh's verdict on the probes of shortly's /readyz (PT-301, PT-316).

Nothing here reaches a cluster or the network: kubectl, curl, date and sleep are fakes on PATH
(kubectl's config is a file that doesn't exist). The script runs unmodified, against a probe
the test scripts: the fake curl answers the n-th probe with the n-th code of the test's list
(the last one from then on), the fake date reads the probe count as the clock (so probe n is
logged at second n, whatever the machine does), and the fake sleep that isn't the probe's own
waits until the whole list has been probed, so the drill's steps all happen after it.
"""

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# What the fake kubectl gives for both instances' logs: one pod's lines after the other's, as
# kubectl may hand them over, and the same ones each time it is run.
INSTANCE_LOGS = "".join(
    f"[pod/shortly-db-{pod}/postgres] 2026-12-21T22:28:{second}Z {line}\n"
    for pod, second, line in [
        (1, "31.100000000", '{"logger":"instance-manager","msg":"Stopping the instance"}'),
        (1, "38.100000000", '{"logger":"instance-manager","msg":"PostgreSQL instance shut down"}'),
        (1, "39.000000000", "not JSON, so not printed"),
        (
            2,
            "35.000000000",
            '{"logger":"postgres","msg":"record","record":{"message":"statement failed",'
            """"query":"ALTER ROLE app PASSWORD 'not-for-the-log'"}}""",
        ),
        (
            2,
            "40.000000000",
            '{"logger":"instance-manager","msg":"Promotion failed",'
            '"error":"the lease is still held"}',
        ),
    ]
)

# The same for the Barman Cloud plugin's sidecar, where restore_command's lookups are logged:
# no `logger`, and the file asked for is in `walName`.
PLUGIN_LOGS = "".join(
    f"[pod/shortly-db-2/plugin-barman-cloud] 2026-12-21T22:28:{second}Z {line}\n"
    for second, line in [
        (
            "41.000000000",
            '{"level":"info","msg":"Restoring WAL file","walName":"00000002.history"}',
        ),
        (
            "36.000000000",
            '{"level":"error","msg":"Error while restoring a file",'
            '"walName":"000000020000000000000005","error":"no such file"}',
        ),
    ]
)

KUBECTL = r"""#!/usr/bin/env bash
d=$(dirname "$0")/..
echo "$*" >>"$d/kubectl-calls"
n() { local v; v=$(cat "$d/$1" 2>/dev/null || echo 0); echo $((v + 1)) >"$d/$1"; echo "$v"; }
ready='{"status":{"conditions":[{"type":"Ready","status":"True"}]}}'
app="get application shortly-staging -o jsonpath={.status.operationState"
follow="-n shortly-staging logs -f -l cnpg.io/cluster=shortly-db -c"
options="--prefix --timestamps --ignore-errors --tail=-1 --since-time="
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
  *"get lease db9c8771.cnpg.io"*) echo cloudnative-pg-abc_0f1e ;;
  *"-n cnpg-system get pod cloudnative-pg-abc -o jsonpath={.spec.nodeName}"*) echo node-a ;;
  # The operator labels the new primary only when asked a third time.
  *"get pods -l cnpg.io/cluster=shortly-db,cnpg.io/instanceRole=primary"*)
    if (($(n labelled) < 2)); then echo; else echo shortly-db-2; fi ;;
  *"cordon node-a"*) ;;
  # The batch pods on the other node: 12 run, 28 have no room. FAKE_EVICTED of them make way.
  "create namespace node-drill-filler" | "delete namespace node-drill-filler "*) ;;
  "-n node-drill-filler apply -f "*) cp "$5" "$d/filler" ;;
  "-n node-drill-filler get pods -o json")
    jq -nc '{items: ([range(12) | {status: {phase: "Running"}}] + [range(28) | {status:
      {phase: "Pending", conditions: [{type: "PodScheduled", reason: "Unschedulable"}]}}])}' ;;
  "-n node-drill-filler get events --field-selector reason=Preempted -o json")
    # FAKE_EARLY of them before the cordon, when the drill first asks.
    if (($(n evictions) < 1)); then e=0; else e=${FAKE_EVICTED:-3}; fi
    jq -nc --argjson n "$((${FAKE_EARLY:-0} + e))" \
      '{items: [range($n) | {involvedObject: {name: "filler-\(.)"}}]}' ;;
  "-n node-drill-filler get events "*) ;;
  "drain node-a"*)
    # Not before each container's logs were read twice (or are being followed for good), so
    # that the repeats are there however slowly the followers start.
    read_twice() {
      [[ -e "$d/follower-pid-$1" ]] || (($(cat "$d/follows-$1" 2>/dev/null || echo 0) >= 2))
    }
    for _ in $(seq 500); do
      read_twice postgres && read_twice plugin-barman-cloud && break
      /bin/sleep 0.02
    done
    echo "node/node-a drained" ;;
  *"$app.startedAt}") echo t0 ;;
  *"$app.startedAt} {.status.operationState.phase}")
    if (($(n sync) < 1)); then echo "t0 Succeeded"; else echo "t1 Succeeded"; fi ;;
  *"application shortly-staging --type merge"*) ;;
  # Both instances' logs of one container (INSTANCE_LOGS, PLUGIN_LOGS). With
  # FAKE_FOLLOW=stays it then follows on, as -f does. With FAKE_PLUGIN=absent the pods have no
  # sidecar: the plugin's call fails.
  "$follow postgres $options"* | "$follow plugin-barman-cloud $options"*)
    c=$8
    count() {
      local k
      k=$(cat "$d/follows-$c" 2>/dev/null || echo 0)
      echo $((k + 1)) >"$d/follows-$c.$$" && mv "$d/follows-$c.$$" "$d/follows-$c"
    }
    if [[ $c == plugin-barman-cloud && "${FAKE_PLUGIN:-}" == absent ]]; then
      count
      echo "error: container $c is not valid" >&2
      exit 1
    fi
    cat "$d/logs-$c"
    if [[ "${FAKE_FOLLOW:-}" == stays ]]; then
      echo $$ >"$d/follower-pid-$c"
      exec /bin/sleep 60
    fi
    echo "lost the stream" >&2
    count ;;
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
    (tmp_path / "logs-postgres").write_text(INSTANCE_LOGS)
    (tmp_path / "logs-plugin-barman-cloud").write_text(PLUGIN_LOGS)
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


def test_the_other_node_is_full_of_batch_pods_and_some_make_way(tmp_path: Path) -> None:
    """PT-380: the drained node's pods find room only by evicting batch ones, which are put on
    any node but the drained one before its cordon, and gone at the end."""
    run, calls = _drill(tmp_path, _answers(*_stretch(11)))
    assert run.returncode == 0, run.stderr + run.stdout
    assert "3 batch pods evicted" in run.stdout
    pod = json.loads((tmp_path / "filler").read_text())["spec"]["template"]["spec"]
    assert pod["priorityClassName"] == "batch"
    required = pod["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
    (field,) = required["nodeSelectorTerms"][0]["matchFields"]
    assert (field["operator"], field["values"]) == ("NotIn", ["node-a"])
    filled = next(i for i, c in enumerate(calls) if c.startswith("-n node-drill-filler apply"))
    cordoned = next(i for i, c in enumerate(calls) if c.endswith("cordon node-a"))
    assert filled < cordoned
    assert any(c.startswith("delete namespace node-drill-filler") for c in calls[cordoned:])


def test_a_drill_that_evicted_no_batch_pod_fails(tmp_path: Path) -> None:
    """Not even when some were evicted before the cordon; and the batch pods are gone."""
    run, calls = _drill(tmp_path, _answers(*_stretch(11)), FAKE_EVICTED="0", FAKE_EARLY="2")
    assert run.returncode == 1
    assert "no batch pod was evicted" in run.stderr
    assert any(c.startswith("delete namespace node-drill-filler") for c in calls)


ACCOUNT_HEADER = "--- shortly-staging/shortly-db: both instances since the cordon ---"
# The fake's postgres lines in time order, and then both containers'.
POSTGRES_ACCOUNT = [
    "2026-12-21T22:28:31.100000000Z shortly-db-1 instance-manager Stopping the instance",
    "2026-12-21T22:28:35.000000000Z shortly-db-2 postgres record statement failed",
    "2026-12-21T22:28:38.100000000Z shortly-db-1 instance-manager PostgreSQL instance shut down",
    "2026-12-21T22:28:40.000000000Z shortly-db-2 instance-manager Promotion failed"
    " the lease is still held",
]
# The times are all different and lead each line, so sorting the strings merges them.
ACCOUNT = sorted(
    [
        *POSTGRES_ACCOUNT,
        "2026-12-21T22:28:36.000000000Z shortly-db-2 plugin-barman-cloud"
        " Error while restoring a file 000000020000000000000005 no such file",
        "2026-12-21T22:28:41.000000000Z shortly-db-2 plugin-barman-cloud"
        " Restoring WAL file 00000002.history",
    ]
)


def _account(stdout: str) -> list[str]:
    lines = stdout.splitlines()
    assert ACCOUNT_HEADER in lines, stdout
    return lines[lines.index(ACCOUNT_HEADER) + 1 :]


def _follows(calls: list[str], container: str) -> list[str]:
    return [c for c in calls if " logs -f " in c and f" -c {container} " in c]


@pytest.mark.parametrize(("failed", "rc"), [(11, 0), (51, 1)], ids=["passing", "failing"])
def test_a_drill_prints_what_both_instances_logged(tmp_path: Path, failed: int, rc: int) -> None:
    """PT-348: the drain deletes the old primary's pod and its log, so both instances' logs
    are followed and printed, pass or fail: each line once however often it was read, in time
    order across the pods and containers (postgres and the Barman Cloud plugin's sidecar), and
    never a statement's text (it can hold a secret)."""
    run, calls = _drill(tmp_path, _answers(*_stretch(failed)))
    assert run.returncode == rc, run.stderr + run.stdout
    assert _account(run.stdout) == ACCOUNT
    postgres = _follows(calls, "postgres")
    plugin = _follows(calls, "plugin-barman-cloud")
    assert len(postgres) >= 2, calls  # there were repeats
    assert len(plugin) >= 2, calls
    # The same call but for the container, from the same moment.
    assert {c.replace(" -c plugin-barman-cloud ", " -c postgres ") for c in plugin} == set(postgres)
    assert "not-for-the-log" not in run.stdout + run.stderr
    assert "lost the stream" not in run.stderr


def test_the_followers_dont_outlive_the_drill(tmp_path: Path) -> None:
    """PT-348: `kubectl logs -f` doesn't end by itself; the drill's exit stops it, for each
    container."""
    _drill(tmp_path, _answers(*_stretch(11)), FAKE_FOLLOW="stays")
    pids = {
        container: int(pid_file.read_text())
        for container in ("postgres", "plugin-barman-cloud")
        if (pid_file := tmp_path / f"follower-pid-{container}").exists()
    }
    running = dict(pids)
    for _ in range(100):
        for container, pid in list(running.items()):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                del running[container]
        if not running:
            break
        time.sleep(0.02)
    for pid in running.values():
        os.kill(pid, signal.SIGKILL)
    assert not running, f"still running after the drill: the kubectl following {[*running]}"
    assert set(pids) == {"postgres", "plugin-barman-cloud"}, f"only followed: {[*pids]}"


def test_a_drill_without_the_plugin_still_accounts_for_postgres(tmp_path: Path) -> None:
    """PT-348: a cluster without the Barman Cloud plugin has no such container; asking for its
    log fails, and the drill's verdict and the postgres lines are what they were."""
    run, calls = _drill(tmp_path, _answers(*_stretch(11)), FAKE_PLUGIN="absent")
    assert run.returncode == 0, run.stderr + run.stdout
    assert "ok   node drill:" in run.stdout
    assert _account(run.stdout) == POSTGRES_ACCOUNT
    assert len(_follows(calls, "plugin-barman-cloud")) >= 2, "the plugin's log wasn't asked for"
    assert "is not valid" not in run.stderr


def _operator_logs(calls: list[str]) -> list[str]:
    return [
        c
        for c in calls
        if c.startswith("-n cnpg-system logs -l app.kubernetes.io/name=cloudnative-pg")
        and "--since=" in c
    ]


def test_a_failed_drill_prints_the_operators_log(tmp_path: Path) -> None:
    """PT-316: what CloudNativePG did in the window is gone with the cluster; the failure
    prints it. PT-348: the old primary's `--previous` container is no longer asked for: its
    pod is deleted, so there never is one."""
    run, calls = _drill(tmp_path, _answers(*_stretch(51)))
    assert run.returncode == 1
    assert not [c for c in calls if "--previous" in c]
    assert _operator_logs(calls), calls


def test_a_passing_drill_doesnt_read_the_operators_log(tmp_path: Path) -> None:
    """PT-348: a passing drill prints the instances' account, not the operator's log."""
    run, calls = _drill(tmp_path, _answers(*_stretch(11)))
    assert run.returncode == 0, run.stderr + run.stdout
    assert ACCOUNT_HEADER in run.stdout
    assert not _operator_logs(calls), calls


def test_a_drill_says_who_led_and_when_the_new_primary_was_labelled(tmp_path: Path) -> None:
    """PT-348: the app reaches a new primary once the operator has labelled it. A green drill
    shows that, and whether it drained the operator that led."""
    run, calls = _drill(tmp_path, _answers(*_stretch(11)))
    assert run.returncode == 0, run.stderr + run.stdout
    assert "CloudNativePG's leader: cloudnative-pg-abc on node-a" in run.stdout
    assert re.search(r"new primary \d+, labelled \d+, drain done", run.stdout), run.stdout
    assert len([c for c in calls if "cnpg.io/instanceRole=primary" in c]) == 3
