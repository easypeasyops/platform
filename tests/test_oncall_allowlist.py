"""scripts/oncall/allowlist.yaml (PT-228): what the on-call agent may do about each alert
without Emrah. It names exactly the alerts in RUNBOOK's alert tables, and no action it may
take alone can change an app's prod.yaml.
"""

import re
import subprocess
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = yaml.safe_load((ROOT / "scripts/oncall/allowlist.yaml").read_text())
TABLE_HEADER = "| Alert | Means | First look |"


def _runbook_alerts() -> set[str]:
    """The alert each row of RUNBOOK's alert tables names: its first cell's `Name`."""
    alerts, in_table = set(), False
    for line in (ROOT / "docs/RUNBOOK.md").read_text().splitlines():
        if line.startswith(TABLE_HEADER):
            in_table = True
        elif not line.startswith("|"):
            in_table = False
        elif in_table and not re.fullmatch(r"\|[ \-|]+\|", line):
            match = re.match(r"\| `(\w+)`", line)
            assert match, f"an alert table row that names no alert: {line[:80]}"
            alerts.add(match[1])
    return alerts


def _may_write(action: dict[str, Any], path: str) -> bool:
    return any(fnmatch(path, glob) for glob in action["writes"]) and not any(
        fnmatch(path, glob) for glob in action.get("never", [])
    )


def _class(alert: str, labels: dict[str, str]) -> str:
    """The class of a firing alert, as the agent reads the file."""
    entry = ALLOWLIST["alerts"].get(alert, {"class": "propose"})
    cond = entry.get("alone_if")
    if (
        entry["class"] == "alone"
        and cond
        and not fnmatch(labels.get(cond["label"], ""), cond["matches"])
    ):
        return "propose"
    return str(entry["class"])


def test_every_runbook_alert_has_a_class_and_no_other() -> None:
    runbook, listed = _runbook_alerts(), set(ALLOWLIST["alerts"])
    assert len(runbook) > 40, "RUNBOOK's alert tables weren't found"
    assert not runbook - listed, f"in RUNBOOK, not in the allowlist: {sorted(runbook - listed)}"
    assert not listed - runbook, f"in the allowlist, not in RUNBOOK: {sorted(listed - runbook)}"


def test_every_entry_follows_the_schema() -> None:
    assert ALLOWLIST["version"] == 1
    for name, alert in ALLOWLIST["alerts"].items():
        assert alert["class"] in {"alone", "propose", "ignore"}, name
        assert alert["reason"].strip(), f"{name}: no reason"
        if "settle" in alert:
            settle = alert["settle"]
            assert type(settle) is int, f"{name}: settle is minutes, an int"
            assert settle > 0, f"{name}: settle must be positive"
        if alert["class"] == "alone":
            assert alert["actions"], f"{name}: alone with no action"
            assert set(alert["actions"]) <= set(ALLOWLIST["actions"]), name
        else:
            assert "actions" not in alert, f"{name}: only an alone alert takes actions"
            assert "alone_if" not in alert, f"{name}: only an alone alert takes alone_if"
    for name, action in ALLOWLIST["actions"].items():
        assert action["does"].strip(), name
        assert isinstance(action["writes"], list), name


def test_argo_cd_sync_failed_settles_in_5_minutes() -> None:
    """PT-243: it clears in about 15 minutes, the default settle, so the check could miss it."""
    assert ALLOWLIST["alerts"]["ArgoCDSyncFailed"]["settle"] == 5


def test_no_action_can_touch_a_prod_yaml() -> None:
    """Every action is one an alone alert may take, so none may change a prod.yaml, here or
    in an app's repo."""
    apps = [path.name for path in (ROOT / "apps").iterdir() if path.is_dir()]
    prod_files = [
        f"apps/{app}/{where}envs/prod.yaml"
        for app in [*apps, "new-app"]
        for where in ["", "deploy/"]
    ]
    for name, action in ALLOWLIST["actions"].items():
        for path in prod_files:
            assert not _may_write(action, path), f"alone action {name} may change {path}"


def test_the_prod_check_can_fail() -> None:
    """The check above isn't vacuous: the actions do write, and a glob that reaches prod is
    caught."""
    actions = ALLOWLIST["actions"]
    assert _may_write(actions["revert-merge"], "deploy/kind/gateway/gateway.yaml")
    assert _may_write(actions["rollback-staging"], "apps/shortly/deploy/envs/staging.yaml")
    assert _may_write({"writes": ["apps/*"]}, "apps/shortly/envs/prod.yaml")


def test_argo_cd_alerts_are_alone_on_staging_only() -> None:
    """Emrah, on #743: an app's prod Application, and the platform's own, are propose."""
    for alert in ["ArgoCDAppUnhealthy", "ArgoCDSyncFailed"]:
        assert _class(alert, {"name": "shortly-staging"}) == "alone"
        assert _class(alert, {"name": "shortly-prod"}) == "propose"
        assert _class(alert, {"name": "kyverno"}) == "propose"
        assert _class(alert, {}) == "propose"
    assert _class("NotInTheFile", {}) == "propose"


def test_every_platform_path_names_a_tracked_file() -> None:
    """A guard on a renamed file guards nothing: `never` still named platform-root.yaml after
    PT-188 made it platform-bootstrap.yaml (PT-284). Each glob of an action on this
    repo matches a file it tracks; an app repo's paths aren't here to check."""
    files = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    dead = [
        f"{name}: {glob}"
        for name, action in ALLOWLIST["actions"].items()
        if action.get("repo") == "the platform's"
        for glob in action["writes"] + action.get("never", [])
        if not any(fnmatch(f, glob) for f in files)
    ]
    assert dead == [], "these globs match no tracked file"
