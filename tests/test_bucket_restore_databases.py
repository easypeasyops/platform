"""scripts/lib/bucket.sh's bucket_restore_databases when an earlier `up` died between moving
a database's backups aside and restoring them (PT-205). On 2026-12-11 that left
cnpg-backups/<ns> empty and the backups in <ns>-rebuilt-<stamp>/<db>, and every later `up`
stopped on "couldn't tell" until the folders were moved back by hand. The next `up` now
restores from the moved folder; a folder that may hold data still stops it."""

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEW = "shop-prod-rebuilt-202612110700"  # the stamp this `up` would move to
OLD = "shop-prod-rebuilt-202612110618"  # where the interrupted `up` moved the backups
LINE = {
    "namespace": "shop-prod",
    "cluster": "shop-db",
    "folder": "shop-prod/shop-db",
    "moved": f"{NEW}/shop-db",
    "secret": "shop-db-backup",
    "before": [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "shop-prod"}},
        {
            "apiVersion": "barmancloud.cnpg.io/v1",
            "kind": "ObjectStore",
            "metadata": {"name": "shop-db-rebuilt", "namespace": "shop-prod"},
            "spec": {"configuration": {"destinationPath": f"s3://cnpg-backups/{NEW}"}},
        },
    ],
    "manifest": {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "metadata": {"name": "shop-db", "namespace": "shop-prod"},
        "spec": {"bootstrap": {"recovery": {"source": "origin"}}},
    },
    "bootstrap": {"initdb": {"database": "shop", "owner": "shop"}},
}
STRANDED = {
    "/buckets/cnpg-backups": f"shop-prod\nshop-prod-rebuilt-202612100117\n{OLD}",
    "/buckets/cnpg-backups/shop-prod": "",
    f"/buckets/cnpg-backups/{OLD}/shop-db/base": "20261211T002300\n20261211T055526",
    "/buckets/cnpg-backups/shop-prod-rebuilt-202612100117/shop-db/base": "20261210T012517",
}


def restore(bucket: dict[str, str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run bucket_restore_databases against a fake bucket (path to listing; fs.mv is
    recorded, and after one shop-prod's folder lists nothing) and fakes of docker, uv and
    kubectl. kubectl's apply and create write what they got to tmp_path."""
    script = f"""
        set -euo pipefail
        CLUSTER=test ROOT="{ROOT}"
        source "{ROOT}/scripts/lib/bucket.sh"
        sleep() {{ :; }}
        docker() {{ :; }}
        bucket_weed() {{
          case $1 in
            "fs.mv "*) echo "$1" >>"$OUT/moves" ;;
            "fs.ls /buckets/cnpg-backups/shop-prod/"*) [ -e "$OUT/moves" ] || bucket_ls "$1" ;;
            "fs.ls "*) bucket_ls "$1" ;;
          esac
        }}
        bucket_ls() {{
          python3 -c 'import json, sys; print(json.load(sys.stdin).get(sys.argv[1], ""), end="")' \\
            "${{1#fs.ls }}" <<<"$BUCKET_JSON"
        }}
        uv() {{ case "$*" in *rebuilt-databases.py*) echo "$LINE_JSON" ;; esac; }}
        kubectl() {{
          case "$*" in
            *"get cluster"*jsonpath*) echo "Cluster in healthy state" ;;
            *"get cluster"*) return 1 ;;
            *apply*) cat >"$OUT/applied.json" ;;
            *create*) cat >"$OUT/created.json" ;;
          esac
        }}
        bucket_restore_databases apps/shop/envs/prod.yaml
    """
    return subprocess.run(
        ["bash", "-c", script],
        env={
            **os.environ,
            "BUCKET_JSON": json.dumps(bucket),
            "LINE_JSON": json.dumps(LINE),
            "OUT": str(tmp_path),
        },
        capture_output=True,
        text=True,
    )


def test_an_interrupted_restore_resumes_from_the_moved_folder(tmp_path: Path) -> None:
    result = restore(STRANDED, tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"cnpg-backups/{OLD}/shop-db, where an interrupted up moved them" in result.stdout
    assert "shop-prod/shop-db restored" in result.stdout
    assert not (tmp_path / "moves").exists()  # nothing moved again
    source = json.loads((tmp_path / "applied.json").read_text())["items"][1]
    assert source["spec"]["configuration"]["destinationPath"] == f"s3://cnpg-backups/{OLD}"
    cluster = json.loads((tmp_path / "created.json").read_text())
    assert cluster["kind"] == "Cluster"
    assert "recovery" in cluster["spec"]["bootstrap"]


def test_an_empty_database_folder_resumes_too(tmp_path: Path) -> None:
    bucket = {
        **STRANDED,
        "/buckets/cnpg-backups/shop-prod": "shop-db",
        "/buckets/cnpg-backups/shop-prod/shop-db": "",
    }
    result = restore(bucket, tmp_path)
    assert result.returncode == 0, result.stderr
    assert f"cnpg-backups/{OLD}/shop-db" in result.stdout


def test_a_folder_with_wal_and_no_base_backup_still_stops_up(tmp_path: Path) -> None:
    bucket = {
        **STRANDED,
        "/buckets/cnpg-backups/shop-prod": "shop-db",
        "/buckets/cnpg-backups/shop-prod/shop-db": "wals",
    }
    result = restore(bucket, tmp_path)
    assert result.returncode == 1
    assert "FAIL: couldn't tell whether cnpg-backups/shop-prod/shop-db" in result.stderr
    assert not (tmp_path / "created.json").exists()


def test_an_empty_folder_with_nothing_moved_aside_still_stops_up(tmp_path: Path) -> None:
    bucket = {"/buckets/cnpg-backups": "shop-prod", "/buckets/cnpg-backups/shop-prod": ""}
    result = restore(bucket, tmp_path)
    assert result.returncode == 1
    assert "FAIL: couldn't tell" in result.stderr
    assert not (tmp_path / "created.json").exists()


def test_a_folder_with_a_base_backup_is_moved_aside_as_before(tmp_path: Path) -> None:
    bucket = {
        "/buckets/cnpg-backups": "shop-prod",
        "/buckets/cnpg-backups/shop-prod": "shop-db",
        "/buckets/cnpg-backups/shop-prod/shop-db": "base\nwals",
        "/buckets/cnpg-backups/shop-prod/shop-db/base": "20261211T055526",
    }
    result = restore(bucket, tmp_path)
    assert result.returncode == 0, result.stderr
    moves = (tmp_path / "moves").read_text()
    assert f"/buckets/cnpg-backups/shop-prod/shop-db /buckets/cnpg-backups/{NEW}/shop-db" in moves
