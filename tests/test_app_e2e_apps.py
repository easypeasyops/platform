"""scripts/app-e2e-apps.py (PT-289): the kind e2e matrix for the apps a platform PR touches.

It runs against the real apps/ folder, as ci.yml's touched-apps-e2e does; expected values are
read from the env files, so a chart or revision bump doesn't break these tests.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/app-e2e-apps.py"
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
OWNER = CONFIG["github"]["org"]
REPOSITORY = f"{OWNER}/{CONFIG['github']['repo']}"
THIS_REF = "f" * 40


def _run(*args: str, paths: str = "") -> tuple[list[dict[str, str]], str]:
    """The script's JSON entries and its stderr; it must exit 0."""
    env = {**os.environ, "GITHUB_REPOSITORY": REPOSITORY, "THIS_REF": THIS_REF}
    done = subprocess.run(
        ["uv", "run", "--script", str(SCRIPT), *args],
        input=paths,
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout), done.stderr


def _env_file(app: str, env: str) -> dict[str, Any]:
    return yaml.safe_load((ROOT / f"apps/{app}/envs/{env}.yaml").read_text())  # type: ignore[no-any-return]


def test_paths_touching_no_app_give_an_empty_matrix() -> None:
    """Fails if a path outside apps/<app>/ (or a file directly in apps/) selected an app."""
    paths = "charts/service/x\napps/applicationset.yaml\napps/front-door-probes.yaml\n"
    entries, stderr = _run(paths=paths)
    assert entries == []
    assert "skip " not in stderr  # uv may log its own install lines there


def test_an_app_in_its_own_repo_runs_its_staging_at_the_pinned_revision() -> None:
    """Fails if the env, repo, ref, context or chart came from anywhere but staging.yaml."""
    pin = _env_file("oncall-drill", "staging")
    entries, _ = _run(paths="apps/oncall-drill/envs/staging.yaml\n")
    assert entries == [
        {
            "app": "oncall-drill",
            "env": "staging",
            "app-repository": pin["values"]["repoURL"]
            .removeprefix("https://github.com/")
            .removesuffix(".git"),
            "app-ref": pin["values"]["revision"],
            "context": "apps/oncall-drill",
            "chart": f"oci://ghcr.io/{OWNER}/charts/service@{pin['chart']['digest']}",
        }
    ]
    assert entries[0]["app-repository"] != REPOSITORY


def test_a_tool_with_values_in_this_repo_runs_at_the_prs_commit() -> None:
    """Fails if app-ref stayed the env file's revision (main) instead of THIS_REF."""
    pin = _env_file("servicemonitor", "ops")
    entries, _ = _run(paths="apps/servicemonitor/project.yaml\n")
    assert len(entries) == 1
    assert entries[0]["env"] == "ops"
    assert entries[0]["app-repository"] == REPOSITORY
    assert entries[0]["app-ref"] == THIS_REF != pin["values"]["revision"]
    assert entries[0]["context"] == "tools/servicemonitor"


def test_prod_only_and_skipped_apps_are_skipped_with_a_reason() -> None:
    """Fails if dbcanary got an entry, or was dropped without a stderr line."""
    paths = "charts/service/x\napps/dbcanary/envs/ops.yaml\n"
    entries, stderr = _run(paths=paths)
    assert entries == []
    assert any(line.startswith("skip dbcanary: ") for line in stderr.splitlines())


def test_shortly_runs_its_staging_at_the_pinned_revision() -> None:
    """Fails if a change under apps/shortly/ gave no single staging entry from staging.yaml."""
    pin = _env_file("shortly", "staging")
    entries, stderr = _run(paths="apps/shortly/envs/staging.yaml\n")
    assert entries == [
        {
            "app": "shortly",
            "env": "staging",
            "app-repository": pin["values"]["repoURL"]
            .removeprefix("https://github.com/")
            .removesuffix(".git"),
            "app-ref": pin["values"]["revision"],
            "context": "apps/shortly",
            "chart": f"oci://ghcr.io/{OWNER}/charts/service@{pin['chart']['digest']}",
        }
    ]
    assert "skip shortly" not in stderr


def test_all_covers_every_app_folder_and_never_prod() -> None:
    """Fails if --all drops an app folder (neither entry nor skip line) or picks prod."""
    entries, stderr = _run("--all")
    folders = {p.name for p in (ROOT / "apps").iterdir() if p.is_dir()}
    lines = [line for line in stderr.splitlines() if line.startswith("skip ")]
    skipped = {line.split()[1].rstrip(":") for line in lines}
    assert {e["app"] for e in entries} | skipped == folders
    assert not {e["app"] for e in entries} & skipped
    assert entries
    assert all(e["env"] != "prod" for e in entries)
