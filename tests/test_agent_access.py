"""An agent's access to the cluster (deploy/platform/agent-access/).

What the agent may do is what the ClusterRole grants, so it is checked here, not trusted to
the agent's tools: read verbs only, the core group by name (never "*", which includes
Secrets), and none of the subresources that act rather than read. A new resource the agent
needs is a line here, in review, like any other permission.
"""

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "deploy/platform/agent-access/agent-access.yaml"
READ = ["get", "list", "watch"]
# Subresources that run something or reach past RBAC: never the agent's.
ACTING = {
    "pods/exec",
    "pods/attach",
    "pods/portforward",
    "pods/proxy",
    "nodes/proxy",
    "services/proxy",
    "serviceaccounts/token",
}


def _docs() -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(MANIFEST.read_text()) if d]


def _one(kind: str) -> dict[str, Any]:
    (doc,) = [d for d in _docs() if d["kind"] == kind]
    return doc


def test_it_only_reads() -> None:
    for rule in _one("ClusterRole")["rules"]:
        assert rule["verbs"] == READ, rule
        assert "nonResourceURLs" not in rule, rule
        assert "resourceNames" not in rule, rule
    assert {d["kind"] for d in _docs()} == {"ServiceAccount", "ClusterRole", "ClusterRoleBinding"}


def test_no_rule_reaches_secrets_or_acts_through_a_subresource() -> None:
    for rule in _one("ClusterRole")["rules"]:
        groups, resources = rule["apiGroups"], rule["resources"]
        assert "*" not in groups, rule
        if "" in groups:
            # The core group, by name: "*" would be every Secret's value.
            assert groups == [""], rule
            assert "*" not in resources, rule
            assert "secrets" not in resources, rule
            assert not [r for r in resources if r.startswith("secrets/")], rule
        assert not ACTING & set(resources), rule


def test_it_binds_the_agent_s_account_and_nothing_else() -> None:
    account = _one("ServiceAccount")
    assert account["automountServiceAccountToken"] is False  # no pod runs as it
    binding = _one("ClusterRoleBinding")
    assert binding["roleRef"]["name"] == _one("ClusterRole")["metadata"]["name"]
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "agent", "namespace": "agent-access"}
    ]
    assert account["metadata"]["namespace"] == "agent-access"


def test_argo_cd_deploys_it_into_a_namespace_the_project_allows() -> None:
    template = (ROOT / "deploy/argocd/platform/templates/applications.yaml").read_text()
    assert "path: deploy/platform/agent-access" in template
    project = yaml.safe_load((ROOT / "deploy/argocd/platform-project.yaml").read_text())
    assert "agent-access" in {d["namespace"] for d in project["spec"]["destinations"]}
