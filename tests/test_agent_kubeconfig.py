"""scripts/agent-kubeconfig.sh: a kubeconfig for the agent's ServiceAccount (deploy/platform/
agent-access/) that holds no token, and the ExecCredential it runs for one. Against a fake
kubectl: no cluster needed.
"""

import json
import os
import stat
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/agent-kubeconfig.sh"


FAKE_KUBECTL = """#!/usr/bin/env bash
# Records its arguments; answers as a cluster where agent-access is synced.
echo "$*" >>"$LOG"
case "$*" in
  *"create token agent"*) echo fake-token ;;
  *"get serviceaccount agent"*) echo agent ;;
  *"jsonpath={.clusters[0].cluster.server}"*) echo https://127.0.0.1:6443 ;;
  *"jsonpath={.clusters[0].cluster.certificate-authority-data}"*) echo Q0EK ;;
  *"auth can-i list pods"*) echo yes ;;
  *"auth can-i get secrets"*) echo "$SECRETS" ;;
  *) exit 1 ;;
esac
"""


def _run(tmp_path: Path, *args: str, secrets: str = "no") -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(FAKE_KUBECTL)
    kubectl.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "LOG": str(tmp_path / "kubectl.log"),
        "SECRETS": secrets,
    }
    return subprocess.run(
        ["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, check=False
    )


def test_token_is_an_exec_credential_for_the_agent_from_your_context(tmp_path: Path) -> None:
    result = _run(tmp_path, "token")
    assert result.returncode == 0, result.stderr
    credential = json.loads(result.stdout)
    assert credential["kind"] == "ExecCredential"
    assert credential["status"] == {"token": "fake-token"}
    log = (tmp_path / "kubectl.log").read_text()
    assert "--context kind-shortly -n agent-access create token agent --duration 1h" in log


def test_the_kubeconfig_holds_no_token_and_only_you_can_read_it(tmp_path: Path) -> None:
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    path = tmp_path / ".kube/agent.yaml"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    config = yaml.safe_load(path.read_text())
    (user,) = config["users"]
    assert set(user["user"]) == {"exec"}  # no token, no client certificate
    assert user["user"]["exec"]["command"] == str(SCRIPT)
    assert user["user"]["exec"]["args"] == ["token"]
    (cluster,) = config["clusters"]
    assert cluster["cluster"]["server"] == "https://127.0.0.1:6443"
    assert config["current-context"] == "agent@shortly"
    assert "fake-token" not in path.read_text()


def test_it_refuses_a_kubeconfig_that_can_read_secrets(tmp_path: Path) -> None:
    result = _run(tmp_path, secrets="yes")
    assert result.returncode != 0
    assert "can read Secrets" in result.stderr
