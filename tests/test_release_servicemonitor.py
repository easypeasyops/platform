"""scripts/release-servicemonitor.sh says STOPPED only for a failure that stops it."""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "release-servicemonitor.sh"


def run_with_the_scripts_trap(body: str) -> subprocess.CompletedProcess[str]:
    lines = SCRIPT.read_text().splitlines()
    setup = [line for line in lines if line.startswith(("set -", "trap "))]
    assert len(setup) == 2, setup
    return subprocess.run(
        ["bash", "-c", "\n".join([*setup, body])], capture_output=True, text=True, check=False
    )


def test_a_failure_the_script_handles_prints_no_stopped() -> None:
    result = run_with_the_scripts_trap(
        "if out=$(false); then :; fi\nstate=$(false) || state=\necho went on"
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, "went on\n", "")


def test_a_failure_that_ends_the_script_prints_one_stopped() -> None:
    result = run_with_the_scripts_trap("sha=$(false)\necho went on")
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.count("STOPPED: line ") == 1
