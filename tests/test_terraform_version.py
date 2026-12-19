"""One Terraform version across the workflows, and Renovate moves every copy (PT-329).

ci.yml validates and tests the modules, terraform-plan.yml plans them and cloud-run.yml
applies and destroys them, each with its own TERRAFORM_VERSION. One that drifts applies with
a Terraform CI never ran; one outside Renovate's manager drifts for good.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"
VERSION = re.compile(r"TERRAFORM_VERSION: (\S+)")


def _versions() -> dict[str, set[str]]:
    found = {f.name: set(VERSION.findall(f.read_text())) for f in sorted(WORKFLOWS.glob("*.yml"))}
    return {name: versions for name, versions in found.items() if versions}


def test_every_workflow_runs_the_same_terraform() -> None:
    versions = _versions()
    assert "ci.yml" in versions, "ci.yml has no TERRAFORM_VERSION: the test lost its subject"
    assert dict.fromkeys(versions, versions["ci.yml"]) == versions


def test_renovates_terraform_manager_matches_every_workflow_that_names_it() -> None:
    renovate = (ROOT / ".github/renovate.json5").read_text()
    manager = re.search(
        r'managerFilePatterns: \[("[^"]+")\],\s*matchStrings: \["TERRAFORM_VERSION: ', renovate
    )
    assert manager, "renovate.json5 has no TERRAFORM_VERSION manager"
    pattern = re.compile(json.loads(manager[1]).strip("/"))
    missed = [n for n in _versions() if not pattern.search(f".github/workflows/{n}")]
    assert missed == [], f"Renovate's Terraform manager doesn't move {missed}"
