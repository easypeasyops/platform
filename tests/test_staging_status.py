"""scripts/staging-status.py (PT-189): a staging Application Synced and Healthy on a chart gets
its status on the commit that pinned that chart. Recorded-shape Argo CD Applications and a
throwaway git repo; nothing reaches a cluster or GitHub.
"""

import importlib.util
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("staging_status", ROOT / "scripts/staging-status.py")
assert _spec
assert _spec.loader
status = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(status)

OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64


def application(name: str, sync: str, health: str, chart: str) -> dict[str, Any]:
    """The fields `kubectl get applications -o json` gives (shortly-staging, 2026-12-13)."""
    return {
        "metadata": {"name": name},
        "spec": {"sources": [
            {"repoURL": "oci://ghcr.io/easypeasyops/charts/service", "chart": "service"},
            {"repoURL": "https://github.com/easypeasyops/links.git"},
            {"repoURL": "https://github.com/easypeasyops/platform.git"},
        ]},
        "status": {
            "sync": {"status": sync, "revisions": [chart, "3438e28" * 5, "5c4524a" * 5]},
            "health": {"status": health},
        },
    }  # fmt: skip


def test_only_a_synced_and_healthy_staging_application_counts() -> None:
    apps = {"items": [
        application("shortly-staging", "Synced", "Healthy", NEW),
        application("shortly-prod", "Synced", "Healthy", OLD),
        application("oncall-drill-staging", "Synced", "Degraded", NEW),
        application("dbcanary-staging", "OutOfSync", "Healthy", NEW),
        application("deploybot-staging", "Synced", "Progressing", NEW),
    ]}  # fmt: skip
    assert status.healthy_charts(apps) == {"shortly": NEW}


def test_a_staging_turned_off_proves_nothing() -> None:
    app = application("shortly-staging", "Synced", "Healthy", NEW)
    app["spec"]["sources"][0]["helm"] = {"parameters": [{"name": "suspended", "value": "true"}]}
    assert status.healthy_charts({"items": [app]}) == {}


def test_the_chart_digest_comes_from_the_chart_source_not_its_position() -> None:
    app = application("shortly-staging", "Synced", "Healthy", NEW)
    app["spec"]["sources"].reverse()
    app["status"]["sync"]["revisions"].reverse()
    assert status.healthy_charts({"items": [app]}) == {"shortly": NEW}


def commit(repo: Path, digest: str, message: str) -> str:
    env_file = repo / "apps/shortly/envs/staging.yaml"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(f"app: shortly\nchart:\n  version: x\n  digest: {digest}\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "-m", message],
        check=True,
    )  # fmt: skip
    return str(status.git(repo, "rev-parse", "HEAD")).strip()


def test_the_status_goes_on_the_newest_commit_that_pinned_the_digest(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    first_new = commit(tmp_path, NEW, "staging to NEW")
    back = commit(tmp_path, OLD, "staging back to OLD")
    again = commit(tmp_path, NEW, "staging to NEW again")
    assert status.pin_commit(tmp_path, "HEAD", "shortly", NEW) == again
    assert status.pin_commit(tmp_path, "HEAD", "shortly", OLD) == back
    assert status.pin_commit(tmp_path, first_new, "shortly", NEW) == first_new
    assert status.pin_commit(tmp_path, "HEAD", "shortly", "sha256:" + "3" * 64) is None


def test_a_commit_that_deleted_the_file_is_not_the_pin(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    pinned = commit(tmp_path, NEW, "staging to NEW")
    subprocess.run(["git", "-C", str(tmp_path), "rm", "-q", "-r", "apps"], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "-m", "staging removed"],
        check=True,
    )  # fmt: skip
    assert status.pin_commit(tmp_path, "HEAD", "shortly", NEW) == pinned


def test_the_status_name_is_the_one_the_prod_pin_check_reads() -> None:
    assert status.status_context("shortly") == "deploy/shortly-staging"


def test_a_status_is_posted_with_the_apps_token_never_a_gh_login(monkeypatch: Any) -> None:
    """Only the App's status counts for a prod pin (PT-290), so gh always gets its token."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(status.subprocess, "run", lambda *args, **kwargs: calls.append(kwargs))
    token = "app-installation-token"  # noqa: S105 (a stand-in; nothing reaches GitHub)
    status.post("5465019" * 5 + "abcde", "shortly", NEW, token)
    assert calls[0]["env"]["GH_TOKEN"] == token
