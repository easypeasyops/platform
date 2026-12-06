"""scripts/app-status.sh: is an app environment's deploy done? The chart-pin and
servicemonitor-release skills run it after a merge. Runs against a stub kubectl that prints
a canned Application and pod list; a CronJob's finished pods are listed unless the script
leaves out phase Succeeded (PT-166).
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/app-status.sh"
DIGEST = "sha256:" + "b" * 64
POD = f"web-1 ghcr.io/easypeasyops/links/shortly@{DIGEST} ready=true restarts=0"


def _run(
    tmp_path: Path, app: str, pods: str, *args: str, succeeded: str = ""
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ " $* " == *" application "* ]]; then printf %s "$FAKE_APP"; '
        'else printf "%s\\n" "$FAKE_PODS"\n'
        '  [[ " $* " == *" --field-selector=status.phase!=Succeeded "* ]] || '
        'printf "%s\\n" "$FAKE_SUCCEEDED"; fi\n'
    )
    kubectl.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_APP": app,
        "FAKE_PODS": pods,
        "FAKE_SUCCEEDED": succeeded,
    }
    return subprocess.run(
        [str(SCRIPT), "shortly-staging", *args], capture_output=True, text=True, env=env
    )


SYNCED = f'Synced Healthy ["{DIGEST}"]  2026-12-02T23:00:00Z'


def test_synced_healthy_and_ready_is_done(tmp_path: Path) -> None:
    result = _run(tmp_path, SYNCED, POD, "--expect", DIGEST)
    assert result.returncode == 0, result.stderr
    assert "done: shortly-staging" in result.stdout


def test_a_cronjobs_finished_pods_dont_hold_it_up(tmp_path: Path) -> None:
    """A CronJob's completed pods always show ready=false (shortly-cleanup-*, 2026-12-06)."""
    finished = POD.replace("web-1", "cleanup-1").replace("ready=true", "ready=false")
    result = _run(tmp_path, SYNCED, POD, "--expect", DIGEST, succeeded=finished)
    assert result.returncode == 0, result.stderr
    assert "cleanup-1" not in result.stdout


@pytest.mark.parametrize(
    ("app", "pods", "args", "why"),
    [
        ("OutOfSync Healthy [] x 2026-12-02T23:00:00Z", POD, (), "sync is OutOfSync"),
        ("Synced Progressing [] x 2026-12-02T23:00:00Z", POD, (), "health is Progressing"),
        (SYNCED, POD.replace("ready=true", "ready=false"), (), "a pod isn't Ready"),
        # A Failed pod (phase Failed, not Succeeded) is still listed, and still not done.
        (SYNCED, f"{POD}\n{POD.replace('ready=true', 'ready=false')}", (), "a pod isn't Ready"),
        (SYNCED, "", (), "no pods"),
        (SYNCED, POD, ("--expect", "sha256:" + "c" * 64), "in neither"),
    ],
)
def test_anything_short_of_done_fails(
    tmp_path: Path, app: str, pods: str, args: tuple[str, ...], why: str
) -> None:
    result = _run(tmp_path, app, pods, *args)
    assert result.returncode == 1
    assert why in result.stderr
