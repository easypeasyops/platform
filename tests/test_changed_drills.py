"""scripts/changed-drills.sh (PT-349): which cloud drills a platform PR runs on kind.

It reads changed paths on stdin and prints a JSON array of drill names.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/changed-drills.sh"
ALL = ["alert", "slack", "canary", "sample-limit", "new-app", "priority"]
# The drills only a cloud runs: kind has no second node to drain and no base to upgrade from.
CLOUD_ONLY = {"scripts/node-drill.sh", "scripts/upgrade-drill.sh"}


def _run(*args: str, paths: str = "") -> list[str]:
    """The script's drills; it must exit 0 and print one line."""
    done = subprocess.run(
        [str(SCRIPT), *args], input=paths, capture_output=True, text=True, cwd=ROOT
    )
    assert done.returncode == 0, done.stderr
    assert len(done.stdout.splitlines()) == 1, done.stdout
    drills: list[str] = json.loads(done.stdout)
    return drills


@pytest.mark.parametrize(
    ("path", "drills"),
    [
        ("scripts/lib/alert-drill.sh", ["alert", "slack"]),
        ("scripts/cloud-run.sh", ["alert", "slack"]),
        ("scripts/cloud/kind.sh", ["alert", "slack"]),
        ("scripts/canary-drill.sh", ["canary"]),
        ("scripts/sample-limit-drill.sh", ["sample-limit"]),
        ("scripts/cloud-new-app.sh", ["new-app"]),
        ("scripts/priority-drill.sh", ["priority"]),
        ("deploy/platform/priority-classes/priority-classes.yaml", ["priority"]),
        ("scripts/lib/e2e-checks.sh", ALL),
        ("scripts/changed-drills.sh", ALL),
        (".github/workflows/drill-e2e.yml", ALL),
        ("docs/RUNBOOK.md", []),
        ("scripts/node-drill.sh", []),
        ("scripts/upgrade-drill.sh", []),
        (".github/workflows/ci.yml", []),
        ("tests/test_canary_wait.py", []),
        ("docs/scripts/canary-drill.sh", []),
        ("scripts/canary-drill.sh.bak", []),
    ],
)
def test_a_changed_path_selects_its_drills(path: str, drills: list[str]) -> None:
    """Fails if a PR changing this path would skip its drill, or run one it can't affect."""
    assert _run(paths=f"{path}\n") == drills


def test_no_changed_paths_select_nothing() -> None:
    """Fails if empty stdin errored or selected a drill."""
    assert _run() == []


def test_drills_come_once_each_in_a_fixed_order() -> None:
    """Fails if the array followed the order of the paths, or repeated a drill."""
    paths = [
        "scripts/cloud-new-app.sh",
        "docs/RUNBOOK.md",
        "scripts/sample-limit-drill.sh",
        "scripts/canary-drill.sh",
        "scripts/cloud-run.sh",
        "scripts/cloud/kind.sh",
        "scripts/lib/e2e-checks.sh",
    ]
    assert _run(paths="".join(f"{p}\n" for p in paths)) == ALL


def test_all_ignores_stdin() -> None:
    """Fails if --all selected by the paths on stdin."""
    assert _run("--all", paths="docs/RUNBOOK.md\n") == ALL


def test_every_cloud_run_drill_is_placed() -> None:
    """Fails if cloud-run.yml gained a drill that kind neither runs nor is listed as cloud-only."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/cloud-run.yml").read_text())
    runs = "\n".join(step.get("run", "") for step in workflow["jobs"]["run"]["steps"])
    scripts = set(re.findall(r"scripts/(?:[\w-]+-drill|cloud-new-app)\.sh", runs))
    named = set(re.findall(r'scripts/cloud-run\.sh"? "\$PROVIDER" ([\w-]+)-drill\b', runs))
    # The patterns still find the drills: a reworded step would leave nothing to check.
    assert CLOUD_ONLY | {"scripts/canary-drill.sh", "scripts/cloud-new-app.sh"} <= scripts
    assert {"alert", "slack"} <= named
    assert named <= set(ALL)
    assert [s for s in sorted(scripts - CLOUD_ONLY) if not _run(paths=f"{s}\n")] == []
