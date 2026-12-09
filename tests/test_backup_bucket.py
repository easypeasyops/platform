"""kind's backup bucket outside the cluster (scripts/lib/bucket.sh, PT-45).

The databases reach the bucket by its in-cluster name, which resolves to a container
beside the kind node; `cluster.sh down` keeps the bucket's volume, and every backup in it,
unless asked to purge it. Docker is a stub here: these tests start nothing.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "scripts/lib/bucket.sh"


def _lib_value(name: str) -> str:
    match = re.search(rf"^{name}=(\S+)", LIB.read_text(), re.M)
    assert match
    return match.group(1)


def test_the_bucket_endpoint_resolves_outside_the_cluster_s_node() -> None:
    """The databases' endpoint names a Service whose DNS answer is the container cluster.sh
    starts beside the node, not a pod: the manifests and the script agree on its name."""
    (service,) = [
        d for d in yaml.safe_load_all((ROOT / "deploy/kind/backups.yaml").read_text()) if d
    ]
    assert service["kind"] == "Service"
    assert service["metadata"]["name"] == "seaweedfs"
    assert service["spec"]["type"] == "ExternalName"
    assert "selector" not in service["spec"]
    container = _lib_value("BUCKET_CONTAINER").replace("$CLUSTER", "shortly")
    assert service["spec"]["externalName"] == container
    assert re.search(r"^CLUSTER=shortly$", (ROOT / "scripts/cluster.sh").read_text(), re.M)
    chart = yaml.safe_load((ROOT / "charts/service/values.yaml").read_text())
    backup = chart["database"]["cluster"]["backup"]
    assert backup["endpointURL"] == "http://seaweedfs.backups.svc:8333"
    assert "-s3.port=8333" in LIB.read_text()
    # And the nightly reads the same container.
    assert f"docker exec {container} " in (ROOT / "scripts/cloud/kind.sh").read_text()


def _down(tmp_path: Path, *args: str) -> tuple[str, list[str]]:
    """bucket_down with a docker that logs its calls and knows the volume."""
    log = tmp_path / "docker.log"
    stub = tmp_path / "docker"
    stub.write_text(f'#!/bin/sh\necho "$*" >>{log}\nexit 0\n')
    stub.chmod(0o755)
    script = f'CLUSTER=shortly; source {LIB}; bucket_down "$@"'
    out = subprocess.run(
        ["bash", "-c", script, "bash", *args],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out, log.read_text().splitlines()


@pytest.mark.parametrize("purge", [False, True])
def test_down_keeps_the_backups_unless_purged(tmp_path: Path, purge: bool) -> None:
    out, calls = _down(tmp_path, *(["--purge-backups"] if purge else []))
    assert "rm -f shortly-backups" in calls
    assert ("volume rm shortly-backups" in calls) is purge
    if purge:
        assert "deleted volume shortly-backups" in out
    else:
        assert "kept in volume shortly-backups" in out
        assert "scripts/cluster.sh down --purge-backups" in out


def test_cluster_sh_hands_down_its_flag_to_the_bucket() -> None:
    text = (ROOT / "scripts/cluster.sh").read_text()
    assert 'down) down "${2:-}" ;;' in text
    assert 'bucket_down "${1:-}"' in text
