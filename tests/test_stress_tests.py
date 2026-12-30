"""scripts/stress-tests.py (PT-378): runs changed test files many times, many at once.

Each test writes its own small test files into tmp_path and runs the script there.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/stress-tests.py"


def _write(path: Path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def _counting(counter: Path, body: str = "pass", name: str = "test_one") -> str:
    """A test that appends a byte to `counter` on each run; `n` is this run's unique number."""
    return (
        f"def {name}() -> None:\n"
        f"    with open({str(counter)!r}, 'ab', buffering=0) as f:\n"
        "        f.write(b'x')\n"
        "        n = f.tell()\n"
        f"    {body}\n"
    )


def _run(cwd: Path, *files: str, runs: int, seconds: int = 600) -> subprocess.CompletedProcess[str]:
    """The script in `cwd`; every STRESS_* is set, so none leaks in from the run of this file."""
    env = os.environ | {
        "STRESS_RUNS": str(runs),
        "STRESS_WORKERS": "2",
        "STRESS_SECONDS": str(seconds),
    }
    return subprocess.run(
        [sys.executable, str(SCRIPT), *files], capture_output=True, text=True, cwd=cwd, env=env
    )


def _output(done: subprocess.CompletedProcess[str]) -> str:
    return f"{done.stdout}\n{done.stderr}"


def test_a_test_failing_1_run_in_20_fails_the_script(tmp_path: Path) -> None:
    """Fails if a rare failure passed, or wasn't named with how often it failed."""
    body = "assert n % 20, 'the twentieth run broke'"
    _write(tmp_path / "tests/test_flaky.py", _counting(tmp_path / "count", body, "test_flaky"))

    done = _run(tmp_path, "tests/test_flaky.py", runs=20)

    assert done.returncode == 1, _output(done)
    lines = done.stdout.splitlines()
    assert "tests/test_flaky.py: failed 1 of 20 runs" in lines, _output(done)
    named = [line for line in lines if "tests/test_flaky.py::test_flaky" in line]
    assert any(re.search(r"\b1 of 20\b", line) for line in named), _output(done)
    assert "the twentieth run broke" in done.stdout, _output(done)


def test_every_file_gets_the_same_number_of_runs(tmp_path: Path) -> None:
    """Fails if passing files failed, or one of them was run more often than another."""
    for name in ("a", "b"):
        _write(tmp_path / f"tests/test_{name}.py", _counting(tmp_path / f"count_{name}"))

    done = _run(tmp_path, "tests/test_a.py", "tests/test_b.py", runs=3)

    assert done.returncode == 0, _output(done)
    for name in ("a", "b"):
        assert f"tests/test_{name}.py: passed 3 of 3 runs" in done.stdout.splitlines()
        assert (tmp_path / f"count_{name}").stat().st_size == 3


def test_a_file_with_only_integration_tests_passes(tmp_path: Path) -> None:
    """Fails if an integration test ran, or "nothing collected" (exit 5) counted as a failure."""
    source = (
        "import pytest\n\n\n"
        "@pytest.mark.integration\n"
        "def test_docker() -> None:\n"
        "    raise AssertionError('ran an integration test')\n"
    )
    _write(tmp_path / "tests/test_docker.py", source)

    done = _run(tmp_path, "tests/test_docker.py", runs=2)

    assert done.returncode == 0, _output(done)
    assert "tests/test_docker.py: passed 2 of 2 runs" in done.stdout.splitlines(), _output(done)


def test_out_of_time_every_file_still_runs_once_and_is_warned_about(tmp_path: Path) -> None:
    """Fails if the time limit left a file unrun, failed it, or cut it short silently."""
    for name in ("a", "b"):
        _write(tmp_path / f"tests/test_{name}.py", _counting(tmp_path / f"count_{name}"))

    done = _run(tmp_path, "tests/test_a.py", "tests/test_b.py", runs=5, seconds=0)

    assert done.returncode == 0, _output(done)
    warnings = [line for line in done.stdout.splitlines() if line.startswith("::warning::")]
    for name in ("a", "b"):
        assert (tmp_path / f"count_{name}").stat().st_size == 1
        assert f"tests/test_{name}.py: passed 1 of 1 runs" in done.stdout.splitlines()
        assert any(f"tests/test_{name}.py" in line for line in warnings), _output(done)


def test_a_tools_test_runs_from_the_tools_folder(tmp_path: Path) -> None:
    """Fails if a tool's test ran from the repo root, without the tool's project."""
    source = (
        "from pathlib import Path\n\n\n"
        "def test_cwd() -> None:\n"
        f"    assert Path.cwd().resolve() == Path({str(tmp_path / 'tools/x')!r}).resolve()\n"
    )
    _write(tmp_path / "tools/x/tests/test_cwd.py", source)

    done = _run(tmp_path, "tools/x/tests/test_cwd.py", runs=1)

    assert done.returncode == 0, _output(done)
    assert "tools/x/tests/test_cwd.py: passed 1 of 1 runs" in done.stdout.splitlines()


def test_the_default_run_count_catches_a_1_in_20_failure() -> None:
    """Fails if the default runs would miss such a test more often than 1 time in 20."""
    found = re.search(r"""STRESS_RUNS["'](?:\s*,|\)\s*or)\s*["']?(\d+)""", SCRIPT.read_text())
    assert found, "no default beside STRESS_RUNS in the script"
    assert 1 - (1 - 1 / 20) ** int(found[1]) >= 0.95


def test_ci_cannot_pass_without_the_stress_tests() -> None:
    """Fails if `ci` passed with the job red or left out, or skipped for any reason but a
    change that touches no test file."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    assert {"stress-scope", "stress-tests"} <= set(jobs["gate"]["needs"])
    gate = "\n".join(step.get("run", "") for step in jobs["gate"]["steps"])
    skippable = set(re.findall(r'\.key == "([\w-]+)"', gate))
    assert "stress-tests" in skippable
    assert "stress-scope" not in skippable
    assert jobs["stress-tests"]["needs"] == "stress-scope"
    assert jobs["stress-tests"]["if"] == "needs.stress-scope.outputs.shards != '[]'"
