"""scripts/rebuilt-databases.py: what `cluster.sh up` creates to bring a rebuilt cluster's
databases back from their backups (PT-186), from renders shaped like the service chart's."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/rebuilt-databases.py"
_spec = importlib.util.spec_from_file_location("rebuilt_databases", SCRIPT)
assert _spec
assert _spec.loader
rebuilt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rebuilt)


def _render(
    path: str = "s3://cnpg-backups/shop-prod", bootstrap: Any = None
) -> list[dict[str, Any]]:
    key = {"name": "shop-db-backup", "key": "ACCESS_KEY_ID"}
    creds = {
        "endpointURL": "http://seaweedfs.backups.svc:8333",
        "s3Credentials": {"accessKeyId": key},
    }
    return [
        {"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster", "metadata": {"name": "shop-db"},
         "spec": {"instances": 1,
                  "bootstrap": bootstrap or {"initdb": {"database": "shop", "owner": "shop"}},
                  "plugins": [{"name": "barman-cloud.cloudnative-pg.io", "isWALArchiver": True,
                               "parameters": {"barmanObjectName": "shop-db"}}]}},
        {"apiVersion": "barmancloud.cnpg.io/v1", "kind": "ObjectStore",
         "metadata": {"name": "shop-db"},
         "spec": {"retentionPolicy": "7d", "configuration": {"destinationPath": path, **creds}}},
        {"apiVersion": "external-secrets.io/v1", "kind": "ExternalSecret",
         "metadata": {"name": "shop-db-backup"}, "spec": {}},
        {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "shop"}},
    ]  # fmt: skip


def _files(tmp: Path, docs: list[dict[str, Any]]) -> tuple[Path, Path]:
    env = tmp / "apps/shop/envs/prod.yaml"
    env.parent.mkdir(parents=True)
    env.write_text("app: shop\nenv: prod\n")
    renders = tmp / "renders"
    renders.mkdir()
    (renders / "shop-prod.yaml").write_text(yaml.safe_dump_all(docs))
    return env, renders


def test_a_database_with_backups_restores_from_its_moved_folder(tmp_path: Path) -> None:
    env, renders = _files(tmp_path, _render())
    got = rebuilt.plan(env, renders / "shop-prod.yaml", "202612100100")
    assert got["folder"] == "shop-prod/shop-db"
    assert got["moved"] == "shop-prod-rebuilt-202612100100/shop-db"
    namespace, secret, store, source = got["before"]
    assert namespace["metadata"]["labels"]["easypeasyops.github.io/app"] == "shop"
    assert namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    assert (secret["kind"], store["metadata"]["name"]) == ("ExternalSecret", "shop-db")
    # The source reads the moved folder with the same keys, and keeps nothing to expire.
    assert source["metadata"]["name"] == "shop-db-rebuilt"
    assert source["spec"]["configuration"]["destinationPath"] == (
        "s3://cnpg-backups/shop-prod-rebuilt-202612100100"
    )
    assert (
        source["spec"]["configuration"]["s3Credentials"]
        == (store["spec"]["configuration"]["s3Credentials"])
    )
    assert "retentionPolicy" not in source["spec"]
    cluster = got["manifest"]
    assert cluster["metadata"] == {"name": "shop-db", "namespace": "shop-prod"}
    assert cluster["spec"]["bootstrap"] == {
        "recovery": {"source": "origin", "database": "shop", "owner": "shop"}
    }
    assert cluster["spec"]["externalClusters"][0]["plugin"]["parameters"] == {
        "barmanObjectName": "shop-db-rebuilt",
        "serverName": "shop-db",
    }
    # What cluster.sh puts back once it is healthy: the chart's own.
    assert got["bootstrap"] == {"initdb": {"database": "shop", "owner": "shop"}}
    # It still archives to its own ObjectStore, the folder the move emptied.
    assert cluster["spec"]["plugins"][0]["parameters"] == {"barmanObjectName": "shop-db"}


def test_an_app_s_own_bootstrap_or_a_bucket_without_keys_isn_t_touched(tmp_path: Path) -> None:
    for i, docs in enumerate([
        _render(bootstrap={"pg_basebackup": {"source": "old"}}),
        _render(path="gs://bucket/shop-prod"),
        [d for d in _render() if d["kind"] != "Cluster"],
    ]):  # fmt: skip
        env, renders = _files(tmp_path / str(i), docs)
        assert rebuilt.plan(env, renders / "shop-prod.yaml", "202612100100") is None


def test_the_script_prints_one_line_per_database(tmp_path: Path) -> None:
    env, renders = _files(tmp_path, _render())
    out = subprocess.run(
        [sys.executable, str(SCRIPT), str(renders), "202612100100", str(env)],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    lines = out.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["namespace"] == "shop-prod"
