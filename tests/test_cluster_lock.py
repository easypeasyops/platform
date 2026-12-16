"""The lock scripts/cluster.sh takes before up, create, install, wake and down (PT-308).

Every tool the script could reach (kind, kubectl, docker, helm, security) is a stub that logs
its call and fails, first on PATH; HOME and CLUSTER_LOCK are under tmp_path. Nothing here
touches a cluster, Docker, Keychain or the network.
"""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STUBBED = ("kind", "kubectl", "docker", "helm", "security")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in STUBBED:
        stub = bin_dir / name
        # also records whether the lock directory existed while the tool ran
        stub.write_text(
            f'#!/bin/sh\necho "{name} $*" >> "{tmp_path}/calls.log"\n'
            f'[ -d "$CLUSTER_LOCK" ] && echo "{name}" >> "{tmp_path}/held.log"\nexit 1\n'
        )
        stub.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "CLUSTER_LOCK": str(tmp_path / "cluster.lock"),
    }


def _run(env: dict[str, str], subcommand: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ROOT / "scripts/cluster.sh"), subcommand],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def _hold(lock: Path, pid: int, subcommand: str) -> None:
    lock.mkdir()
    (lock / "pid").write_text(f"{pid}\n")
    (lock / "subcommand").write_text(f"{subcommand}\n")


def test_a_lock_held_by_a_live_pid_stops_the_run_and_changes_nothing(
    env: dict[str, str], tmp_path: Path
) -> None:
    """Held by a live PID: exit non-zero, name the holder, call no tool, keep the lock as is."""
    lock = Path(env["CLUSTER_LOCK"])
    _hold(lock, os.getpid(), "up")

    result = _run(env, "create")

    assert result.returncode != 0
    assert f"PID {os.getpid()} (up)" in result.stderr
    assert _calls(tmp_path) == []
    assert (lock / "pid").read_text() == f"{os.getpid()}\n"
    assert (lock / "subcommand").read_text() == "up\n"


def test_a_lock_of_a_dead_pid_is_reported_stale_and_taken_over(
    env: dict[str, str], tmp_path: Path
) -> None:
    """A dead holder: stderr says stale and its PID, the run goes on (reaches kind), lock freed."""
    child = subprocess.Popen(["true"])
    child.wait()
    lock = Path(env["CLUSTER_LOCK"])
    _hold(lock, child.pid, "up")

    result = _run(env, "create")

    assert "stale" in result.stderr
    assert str(child.pid) in result.stderr
    assert any(call.startswith("kind") for call in _calls(tmp_path))
    assert result.returncode != 0  # the kind stub fails
    assert not lock.exists()


def test_the_lock_is_released_when_the_subcommand_fails(
    env: dict[str, str], tmp_path: Path
) -> None:
    """No lock present, kind fails: the lock was held while kind ran, and is gone after."""
    lock = tmp_path / "state" / "cluster.lock"  # "state" does not exist yet
    env["CLUSTER_LOCK"] = str(lock)

    result = _run(env, "create")

    assert result.returncode != 0
    assert any(call.startswith("kind") for call in _calls(tmp_path))
    held = tmp_path / "held.log"
    assert held.exists()
    assert "kind" in held.read_text().split()
    assert not lock.exists()
