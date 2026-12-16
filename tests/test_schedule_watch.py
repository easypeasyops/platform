"""scripts/schedule-watch.py (PT-293): the cron-to-period logic, the late/red/skipped/fine
verdicts, and the CLI that names only the scheduled workflows that are off schedule."""

import importlib.util
import json
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/schedule-watch.py"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
GRACE = timedelta(hours=12)
WEEKLY = ["41 13 * * 1"]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schedule_watch", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conclusion: str | None, age: timedelta, status: str = "completed") -> dict[str, Any]:
    return {
        "status": status,
        "conclusion": conclusion,
        "created_at": (NOW - age).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "html_url": "https://github.com/o/r/actions/runs/42",
    }


def _problem(latest: dict[str, Any] | None, registered_ago: timedelta = timedelta(days=90)) -> Any:
    return _load().problem(WEEKLY, latest, NOW - registered_ago, NOW, GRACE)


@pytest.mark.parametrize(
    ("crons", "expected"),
    [
        (["41 13 * * 1"], timedelta(days=7)),
        (["53 */3 * * *"], timedelta(hours=3)),
        (["47 */6 * * *"], timedelta(hours=6)),
        (["17 10 * * *"], timedelta(days=1)),
        (["0 9 * * 1", "0 9 * * 4"], timedelta(days=4)),
        (["0 9 * * 1-5"], timedelta(days=3)),
        (["0 9 * * 7"], timedelta(days=7)),
        (["0 9,21 * * *"], timedelta(hours=12)),
    ],
)
def test_period_is_the_longest_gap(crons: list[str], expected: timedelta) -> None:
    assert _load().period(crons) == expected


def test_every_scheduled_workflow_in_the_repo_has_a_readable_period() -> None:
    module = _load()
    found = 0
    for path in sorted((ROOT / ".github/workflows").glob("*.y*ml")):
        schedule = (yaml.safe_load(path.read_text()).get(True) or {}).get("schedule")
        if schedule:
            found += 1
            period = module.period([s["cron"] for s in schedule])
            assert timedelta(hours=1) <= period <= timedelta(days=8), path.name
    assert found


@pytest.mark.parametrize(
    "latest",
    [
        _run("success", timedelta(days=1)),
        _run("skipped", timedelta(days=1)),
        _run("cancelled", timedelta(days=1)),
        _run(None, timedelta(minutes=5), status="in_progress"),
    ],
    ids=["success", "skipped", "cancelled", "running"],
)
def test_fine_runs_report_nothing(latest: dict[str, Any]) -> None:
    assert _problem(latest) is None


def test_new_workflow_without_a_run_is_fine() -> None:
    assert _problem(None, registered_ago=timedelta(days=2)) is None


@pytest.mark.parametrize(("hours", "late"), [(30, False), (37, True)])
def test_a_sub_daily_cron_gets_a_day_plus_grace(hours: int, late: bool) -> None:
    latest = _run("success", timedelta(hours=hours))
    reason = _load().problem(["53 */3 * * *"], latest, NOW - timedelta(days=90), NOW, GRACE)
    assert (reason is not None) is late


def test_old_workflow_without_a_run_is_late() -> None:
    assert "no scheduled run since" in _problem(None, registered_ago=timedelta(days=30))


def test_a_stale_run_is_late() -> None:
    assert "no scheduled run since" in _problem(_run("success", timedelta(days=20)))


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_red_run_names_the_conclusion_and_the_run(conclusion: str) -> None:
    reason = _problem(_run(conclusion, timedelta(days=1)))
    assert conclusion in reason
    assert "https://github.com/o/r/actions/runs/42" in reason


def test_red_and_late_say_both() -> None:
    reason = _problem(_run("failure", timedelta(days=20)))
    assert "failure" in reason
    assert "no scheduled run since" in reason


def _fake_gh(bin_dir: Path, answers: dict[str, Any]) -> None:
    bin_dir.mkdir()
    (bin_dir / "answers.json").write_text(json.dumps(answers))
    gh = bin_dir / "gh"
    gh.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "answers = json.loads((Path(__file__).parent / 'answers.json').read_text())\n"
        "for key, value in answers.items():\n"
        "    if sys.argv[-1].endswith(key):\n"
        "        print(json.dumps(value))\n"
        "        sys.exit(0)\n"
        "sys.exit('unexpected: ' + ' '.join(sys.argv))\n"
    )
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)


def _watch(tmp_path: Path, last_runs: dict[str, timedelta]) -> subprocess.CompletedProcess[str]:
    workflows = tmp_path / "wf"
    workflows.mkdir(exist_ok=True)
    cron = "on:\n  schedule:\n    - cron: '41 13 * * 1'\njobs: {}\n"
    (workflows / "fine.yml").write_text("name: Fine\n" + cron)
    (workflows / "late.yml").write_text("name: Late\n" + cron)
    (workflows / "plain.yml").write_text("name: Plain\non: push\njobs: {}\n")
    answers: dict[str, Any] = {}
    for file, age in last_runs.items():
        meta = {"name": file.title(), "created_at": "2026-01-01T00:00:00Z"}
        answers[f"workflows/{file}.yml"] = meta
        answers[f"workflows/{file}.yml/runs?event=schedule&per_page=1"] = {
            "workflow_runs": [_run("success", age)]
        }
    # Longest key first so the runs path is not shadowed by the file path.
    _fake_gh(tmp_path / "bin", dict(sorted(answers.items(), key=lambda kv: -len(kv[0]))))
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin"}
    return subprocess.run(
        [sys.executable, SCRIPT, "--workflows", workflows, "--now", NOW.isoformat()],
        capture_output=True,
        text=True,
        env=env,
    )


def test_cli_names_only_the_late_workflow(tmp_path: Path) -> None:
    run = _watch(tmp_path, {"fine": timedelta(days=1), "late": timedelta(days=30)})
    assert run.returncode == 0, run.stderr
    assert "Scheduled workflows off schedule" in run.stdout.splitlines()[0]
    assert "late.yml" in run.stdout
    assert "fine.yml" not in run.stdout
    assert "plain.yml" not in run.stdout


def test_cli_prints_nothing_when_all_fine(tmp_path: Path) -> None:
    run = _watch(tmp_path, {"fine": timedelta(days=1), "late": timedelta(days=2)})
    assert (run.returncode, run.stdout) == (0, "")
