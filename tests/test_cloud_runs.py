"""After a cloud run or reaper (PT-158): the GKE and EKS runs on one commit side by side
(scripts/cloud-pair.sh), and a red one in Slack (scripts/ci-slack.sh). Nothing here calls
GitHub or Slack: gh and curl are fakes."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
FAKE_TOKEN = "xoxb-fake"  # noqa: S105 # a test value, never a real token


def _run(tmp_path: Path, script: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [ROOT / "scripts" / script, *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", **env},
        capture_output=True,
        text=True,
        check=False,
    )


def _fake(tmp_path: Path, tool: str, body: str) -> None:
    path = tmp_path / tool
    path.write_text(f"#!/usr/bin/env bash\n{body}\n")
    path.chmod(0o755)


def test_the_pair_shows_each_clouds_run_on_the_commit(tmp_path: Path) -> None:
    gke = [
        {
            "status": "completed",
            "conclusion": "success",
            "startedAt": "2026-12-14T13:41:00Z",
            "updatedAt": "2026-12-14T14:20:30Z",
            "url": "https://github.com/o/r/actions/runs/1",
            "event": "schedule",
        }
    ]
    eks = [{**gke[0], "status": "in_progress", "conclusion": "", "url": "https://x/2"}]
    _fake(
        tmp_path,
        "gh",
        f"case \"$*\" in\n  *gke-e2e.yml*) echo '{json.dumps(gke)}' ;;\n"
        f"  *eks-e2e.yml*) echo '{json.dumps(eks)}' ;;\nesac",
    )
    run = _run(tmp_path, "cloud-pair.sh", "0123456789abcdef")
    assert run.returncode == 0, run.stderr
    assert "### Cloud runs on 0123456789ab" in run.stdout
    assert "| GKE | success | 39 min | [schedule](https://github.com/o/r/actions/runs/1) |" in (
        run.stdout
    )
    assert "| EKS | in_progress |  | [schedule](https://x/2) |" in run.stdout


def test_a_cloud_without_a_run_on_the_commit_says_so(tmp_path: Path) -> None:
    _fake(tmp_path, "gh", "echo '[]'")
    run = _run(tmp_path, "cloud-pair.sh", "abc")
    assert run.returncode == 0, run.stderr
    assert "| GKE | no run | | |" in run.stdout
    assert "| EKS | no run | | |" in run.stdout


def test_no_token_posts_nothing_and_passes(tmp_path: Path) -> None:
    _fake(tmp_path, "curl", "exit 9")
    run = _run(tmp_path, "ci-slack.sh", "EKS e2e is red", SLACK_BOT_TOKEN="")
    assert run.returncode == 0, run.stderr
    assert "no SLACK_BOT_TOKEN: not posted to #platform-alerts" in run.stdout


def test_the_post_keeps_the_token_off_the_command_line(tmp_path: Path) -> None:
    calls = tmp_path / "curl-calls"
    _fake(tmp_path, "curl", f'echo "$*" >{calls}; cat >>{calls}; echo \'{{"ok": true}}\'')
    run = _run(tmp_path, "ci-slack.sh", "EKS e2e is red", SLACK_BOT_TOKEN=FAKE_TOKEN)
    assert run.returncode == 0, run.stderr
    assert "posted to #platform-alerts" in run.stdout
    args, config = calls.read_text().split("\n", 1)
    assert FAKE_TOKEN not in args
    assert '"channel":"#platform-alerts"' in args.replace(" ", "")
    assert f'header = "Authorization: Bearer {FAKE_TOKEN}"' in config


def test_a_refused_post_fails(tmp_path: Path) -> None:
    _fake(tmp_path, "curl", 'cat >/dev/null; echo \'{"ok": false, "error": "not_in_channel"}\'')
    run = _run(tmp_path, "ci-slack.sh", "x", SLACK_BOT_TOKEN=FAKE_TOKEN)
    assert run.returncode == 1
    assert "Slack refused the post to #platform-alerts: not_in_channel" in run.stderr


def test_every_cloud_run_and_reaper_is_reported() -> None:
    workflows = ROOT / ".github/workflows"
    names = {
        yaml.safe_load(p.read_text())["name"]
        for p in workflows.glob("*.yml")
        if p.name.startswith(("gke-", "eks-")) and p.name.endswith(("-e2e.yml", "-reaper.yml"))
    }
    on: dict[str, Any] = yaml.safe_load((workflows / "cloud-runs.yml").read_text())[True]
    assert set(on["workflow_run"]["workflows"]) >= names
