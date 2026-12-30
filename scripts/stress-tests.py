#!/usr/bin/env python3
"""Run each test file many times at once, so a timing-dependent test fails on its own PR (PT-378).

    python3 scripts/stress-tests.py tests/test_a.py tools/servicemonitor/tests/test_b.py

ci.yml's stress-tests jobs give it the test files a PR adds or changes. For CI: it loads
every CPU on purpose, so don't run it on the laptop, whose VM prod shares.

Each run is a pytest process of its own on one file, several to a CPU, so tests wait for the
CPU as they do on a busy runner. A test that fails 1 time in 20 gets past 60 runs 1 time in
20 (0.95 ** 60 = 0.046). Files take turns; after a file's first run, none starts that its
slowest so far says would end past STRESS_SECONDS, so a slow file gets fewer runs,
with a warning, not a slow PR. `integration` tests are left out.
"""

import collections
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RUNS = int(os.environ.get("STRESS_RUNS", "60"))
WORKERS = int(os.environ.get("STRESS_WORKERS", 4 * (os.cpu_count() or 1)))
SECONDS = float(os.environ.get("STRESS_SECONDS", "180"))
PASSED = (0, 5)  # 5: no test left once `integration` is out


def pytest(path: str, tmp: str) -> tuple[int, str]:
    """One run of the file, from its project's folder; its exit code and output."""
    before, _, name = f"/{path}".rpartition("/tests/")
    project = Path(before.lstrip("/") or ".").resolve()
    python = project / ".venv/bin/python"
    done = subprocess.run(
        [
            str(python) if python.exists() else sys.executable,
            *("-m", "pytest", "-m", "not integration", "-rfE", "-p", "no:cacheprovider"),
            *("-o", "addopts="),  # they start xdist's workers or measure coverage
            f"--basetemp={tmp}",
            f"tests/{name}",
        ],
        cwd=project,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return done.returncode, done.stdout


def main(files: list[str]) -> int:
    deadline = time.monotonic() + SECONDS
    longest = dict.fromkeys(files, 0.0)  # each file's slowest run so far, in seconds

    def run(turn: int, path: str, tmp: str) -> tuple[int, str] | None:
        start = time.monotonic()
        if turn and start + longest[path] > deadline:
            return None
        result = pytest(path, tmp)
        longest[path] = max(longest[path], time.monotonic() - start)
        return result

    with (
        tempfile.TemporaryDirectory() as tmp,
        concurrent.futures.ThreadPoolExecutor(WORKERS) as pool,
    ):
        started = [
            (path, pool.submit(run, turn, path, f"{tmp}/{turn}-{i}"))
            for turn in range(RUNS)
            for i, path in enumerate(files)
        ]
        done = [(path, result) for path, one in started if (result := one.result())]

    red = False
    for path in files:
        outputs = [out for ran, (code, out) in done if ran == path and code not in PASSED]
        n = sum(ran == path for ran, _ in done)
        if n < RUNS:
            print(f"::warning::{path}: time for {n} of {RUNS} runs")
        if not outputs:
            print(f"{path}: passed {n} of {n} runs")
            continue
        red = True
        print(f"::group::{path}: one failing run\n{outputs[0]}\n::endgroup::")
        print(f"::error::A test in {path} fails some or all of its runs: read this job's log")
        print(f"{path}: failed {len(outputs)} of {n} runs")
        ids = [re.findall(r"^(?:FAILED|ERROR) (.+?)(?: - |$)", out, re.M) for out in outputs]
        tests = collections.Counter(test for one in ids for test in set(one))
        for test, times in tests.most_common():
            print(f"  {test}: {times} of {n}")
    return 1 if red else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
