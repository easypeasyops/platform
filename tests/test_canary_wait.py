"""The canaries wait, for a bounded time, for what they reach before their one try (PT-212).

A run a laptop wake starts lands before DNS and the network are back. Each canary's wait is
run here as written in its manifest, against a target that answers late (the run goes on) and
one that never does (the run fails within the bound), on a clock the stubs move. The
provenance canary also waits for Kyverno's webhook, which isn't serving yet after a wake.

The dbcanary writer's bounds must not count a laptop sleep (PT-347): its wait and its insert
run under `timeout` (a monotonic timer), not `date`, and the Job's activeDeadlineSeconds
(wall clock) is only a far-off backstop. The stubs keep two clocks: the one `sleep` moves
(monotonic) and the one `date` reads, which a test can make jump ahead (a sleep).
"""

import os
import re
import socket
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
BOUND = 60


def _provenance_wait() -> str:
    docs = yaml.safe_load_all((ROOT / "deploy/kind/provenance-canary.yaml").read_text())
    (cron,) = [d for d in docs if d["kind"] == "CronJob"]
    (init,) = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["initContainers"]
    assert init["command"][:2] == ["python", "-c"]
    return str(init["command"][2])


def _run_provenance_wait(
    monkeypatch: pytest.MonkeyPatch, answers_after: dict[str, float], clock: list[float]
) -> None:
    """Run the init container's code; each host answers once clock[0] reaches its time."""

    def connect(address: tuple[str, int], timeout: float) -> Any:
        host, port = address
        assert port == 443
        if clock[0] < answers_after[host]:
            raise ConnectionRefusedError(f"{host}: connection refused")
        return socket.socket()

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    exec(_provenance_wait(), {})  # noqa: S102 - the manifest's own code, under test


GHCR, KYVERNO = "ghcr.io", "kyverno-svc.kyverno.svc"


def test_the_provenance_canary_goes_on_once_ghcr_and_kyverno_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [0.0]
    _run_provenance_wait(monkeypatch, {GHCR: 20, KYVERNO: 40}, clock)
    assert clock[0] == 40


@pytest.mark.parametrize("down", [GHCR, KYVERNO])
def test_the_provenance_canary_fails_within_the_bound(
    monkeypatch: pytest.MonkeyPatch, down: str
) -> None:
    clock = [0.0]
    answers_after = {GHCR: 0.0, KYVERNO: 0.0, down: float("inf")}
    with pytest.raises(SystemExit, match=rf"{re.escape(down)}:443 still unreachable after 60s"):
        _run_provenance_wait(monkeypatch, answers_after, clock)
    assert BOUND <= clock[0] <= BOUND + 2


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run_dbcanary_write(
    tmp_path: Path, answers_after: int, wall_jump: int = 0
) -> tuple[subprocess.CompletedProcess[str], int]:
    """Run the writer's command; the database answers once the clock reaches answers_after.
    `sleep` moves the clock (monotonic); `date` reads it, plus wall_jump from its second call
    on (the laptop slept). `timeout N cmd` runs cmd with a deadline on the clock: the next
    `sleep` past it kills the shell running cmd, and timeout exits 124. Each call is logged
    to tmp_path/timeout.log as "N cmd". Returns the run and the clock when it ended."""
    values = yaml.safe_load((ROOT / "tools/dbcanary/deploy/service/values.yaml").read_text())
    command = values["cronJobs"]["write"]["command"]
    assert command[:2] == ["sh", "-c"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    clock = tmp_path / "clock"
    clock.write_text("1000\n")
    calls = tmp_path / "date-calls"
    calls.write_text("0\n")
    _stub(
        bin_dir,
        "date",
        f'n=$(cat "{calls}"); echo $((n + 1)) > "{calls}"; j=0; [ "$n" -gt 0 ] && j={wall_jump}; '
        f'echo $(( $(cat "{clock}") + j ))',
    )
    _stub(
        bin_dir,
        "sleep",
        f'now=$(( $(cat "{clock}") + $1 )); echo $now > "{clock}"; '
        '[ -n "$FAKE_DEADLINE" ] && [ "$now" -ge "$FAKE_DEADLINE" ] && kill -TERM $PPID; true',
    )
    _stub(bin_dir, "pg_isready", f'[ "$(cat "{clock}")" -ge {1000 + answers_after} ]')
    _stub(bin_dir, "psql", 'echo "psql $*"')
    _stub(
        bin_dir,
        "timeout",
        f'echo "$1 $2" >> "{tmp_path / "timeout.log"}"; budget=$1; shift\n'
        f'FAKE_DEADLINE=$(( $(cat "{clock}") + budget )) "$@"; rc=$?\n'
        '[ "$rc" -eq 143 ] && exit 124; exit $rc',
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DATABASE_URL": "postgresql://db",
    }
    env.pop("FAKE_DEADLINE", None)
    run = subprocess.run(["sh", "-c", command[2]], capture_output=True, text=True, env=env)
    return run, int(clock.read_text()) - 1000


def test_the_dbcanary_writer_goes_on_once_the_database_answers(tmp_path: Path) -> None:
    run, waited = _run_dbcanary_write(tmp_path, answers_after=20)
    assert run.returncode == 0, run.stderr
    assert waited == 20
    assert run.stdout.startswith("psql postgresql://db --no-psqlrc -v ON_ERROR_STOP=1 -c ")
    assert "INSERT INTO beats DEFAULT VALUES" in run.stdout


def test_the_dbcanary_writer_fails_within_the_bound(tmp_path: Path) -> None:
    run, waited = _run_dbcanary_write(tmp_path, answers_after=10**6)
    assert run.returncode == 1
    assert "the database still doesn't answer after 60s" in run.stderr
    assert "psql" not in run.stdout
    assert BOUND <= waited <= BOUND + 2


def test_the_dbcanary_writer_wait_does_not_count_a_laptop_sleep(tmp_path: Path) -> None:
    run, waited = _run_dbcanary_write(tmp_path, answers_after=20, wall_jump=16 * 60)
    assert run.returncode == 0, run.stderr
    assert waited == 20
    assert "INSERT INTO beats DEFAULT VALUES" in run.stdout


def test_the_dbcanary_insert_is_bounded_and_the_job_deadline_is_a_backstop(
    tmp_path: Path,
) -> None:
    run, _ = _run_dbcanary_write(tmp_path, answers_after=0)
    assert run.returncode == 0, run.stderr
    log = tmp_path / "timeout.log"
    budgets = (
        {line.split()[1]: int(line.split()[0]) for line in log.read_text().splitlines()}
        if log.exists()
        else {}
    )
    assert budgets.get("psql", 0) > 0, "psql does not run under timeout"
    values = yaml.safe_load((ROOT / "tools/dbcanary/deploy/service/values.yaml").read_text())
    deadline = values["cronJobs"]["write"]["activeDeadlineSeconds"]
    assert deadline >= 12 * 3600
    assert deadline > 3 * (BOUND + budgets["psql"])
