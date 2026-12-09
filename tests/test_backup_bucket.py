"""kind's backup bucket outside the cluster (scripts/lib/bucket.sh, PT-45).

`cluster.sh down` keeps the bucket's volume, and every backup in it, unless asked to purge
it; the container runs the same SeaweedFS as the in-cluster StatefulSet. Docker is a stub
here: these tests start nothing.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / "scripts/lib/bucket.sh"


def _bucket_image() -> str:
    match = re.search(r"^BUCKET_IMAGE=(\S+)$", LIB.read_text(), re.M)
    assert match
    return match.group(1)


def test_the_outside_bucket_runs_the_in_cluster_bucket_s_seaweedfs() -> None:
    docs = [d for d in yaml.safe_load_all((ROOT / "deploy/kind/backups.yaml").read_text()) if d]
    (sts,) = [d for d in docs if d["kind"] == "StatefulSet"]
    (container,) = sts["spec"]["template"]["spec"]["containers"]
    assert _bucket_image() == "docker.io/" + container["image"]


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
