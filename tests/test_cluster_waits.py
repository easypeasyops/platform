"""Two waits in scripts/cluster.sh fail when what they wait for wasn't seen (PT-330).

`wake` must exit non-zero when kube-controller-manager's restart wasn't observed:
scripts/wake-watch.py retries only a failing wake. `wait_synced` must not pass on
Synced/Healthy while Argo CD hasn't consumed the refresh it was asked for: that state can be
the stale one from before the new commit.

kubectl, docker and sleep are stubs first on PATH (sleep returns at once); HOME and
CLUSTER_LOCK are under tmp_path. Nothing here touches a cluster, Docker or the network.
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLUSTER_SH = ROOT / "scripts/cluster.sh"

# The kubectl stub: answers from files in $STUB_DIR, logs every call.
KUBECTL = """#!/bin/sh
echo "kubectl $*" >> "$STUB_DIR/calls.log"
case "$*" in
  *"restartCount}/"*) cat "$STUB_DIR/restart-ready" ;;
  *restartCount*) cat "$STUB_DIR/restart-before" ;;
  *"argocd\\.argoproj\\.io/refresh}"*) cat "$STUB_DIR/annotation" ;;
  *"sync.status}/"*) cat "$STUB_DIR/state" ;;
esac
exit 0
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {"kubectl": KUBECTL, "docker": "#!/bin/sh\nexit 0\n", "sleep": "#!/bin/sh\nexit 0\n"}
    for name, body in stubs.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    for name in ("restart-before", "restart-ready", "annotation", "state"):
        (tmp_path / name).write_text("")
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "CLUSTER_LOCK": str(tmp_path / "cluster.lock"),
        "STUB_DIR": str(tmp_path),
    }


def _wake(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CLUSTER_SH), "wake"], env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _wait_synced(env: dict[str, str], timeout: int = 2) -> subprocess.CompletedProcess[str]:
    """The real wait_synced, cut from cluster.sh (sourcing it runs its subcommand dispatch)."""
    script = (
        "set -euo pipefail\n"
        f"eval \"$(sed -n '/^wait_synced() {{/,/^}}/p' '{CLUSTER_SH}')\"\n"
        "declare -F wait_synced >/dev/null\n"
        f"wait_synced demo {timeout}\n"
    )
    return subprocess.run(
        ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False
    )


def test_wake_fails_when_the_restart_count_never_rises(env: dict[str, str], tmp_path: Path) -> None:
    (tmp_path / "restart-before").write_text("3")
    (tmp_path / "restart-ready").write_text("3/true")

    result = _wake(env)

    assert result.returncode != 0
    assert "kube-controller-manager" in result.stderr
    assert "restarted (restarts" not in result.stdout
    assert not Path(env["CLUSTER_LOCK"]).exists()


def test_wake_succeeds_when_the_count_rises_and_the_pod_is_ready(
    env: dict[str, str], tmp_path: Path
) -> None:
    (tmp_path / "restart-before").write_text("3")
    (tmp_path / "restart-ready").write_text("4/true")

    result = _wake(env)

    assert result.returncode == 0, result.stderr
    assert "kube-controller-manager restarted (restarts: 4)" in result.stdout


def test_wait_synced_does_not_pass_while_the_refresh_is_not_consumed(
    env: dict[str, str], tmp_path: Path
) -> None:
    (tmp_path / "annotation").write_text("normal")
    (tmp_path / "state").write_text("Synced/Healthy")

    result = _wait_synced(env)

    assert result.returncode != 0
    assert "refresh" in result.stderr


def test_wait_synced_passes_once_the_refresh_is_consumed(
    env: dict[str, str], tmp_path: Path
) -> None:
    (tmp_path / "state").write_text("Synced/Healthy")

    result = _wait_synced(env)

    assert result.returncode == 0, result.stderr
    assert "kubectl -n argocd annotate application demo" in (tmp_path / "calls.log").read_text()
