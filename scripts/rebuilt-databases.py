#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""What `cluster.sh up` creates to bring a rebuilt cluster's databases back from their backups.

    uv run --script scripts/rebuilt-databases.py <render dir> <stamp> <env file>...

The render dir is check-apps.py's --out: each env file's app as Argo CD will render it,
in <app>-<env>.yaml. For each app whose render has a CloudNativePG Cluster archiving to the
backup bucket with keys (the service chart's database.cluster, backups on), prints one JSON
line: the database, its folder in the bucket (cnpg-backups/<folder>), where `up` moves it
aside (<prefix>-rebuilt-<stamp>/<cluster>), and the objects to create before the app's
Application exists (PT-186):

  before     the namespace, with the labels the apps' ApplicationSet gives it; the keys'
             ExternalSecret and the ObjectStore, as rendered; and an ObjectStore
             <cluster>-rebuilt reading the moved folder
  manifest   the rendered Cluster, bootstrapped by `recovery` from the moved folder instead
             of initdb: the same database and owner, the same server name. It archives to
             its own folder, which the move left empty.
  bootstrap  the render's own bootstrap (initdb), which cluster.sh puts back once the
             Cluster is healthy, so Argo CD then adopts it as the chart renders it.

A database whose bootstrap isn't the chart's initdb (an app's own), or that reaches its
bucket without keys, isn't listed: it starts as Argo CD creates it.
cluster.sh decides whether the folder holds a backup and whether the Cluster is new.
"""

import json
import sys
from pathlib import Path
from typing import Any

import yaml

BUCKET = "s3://cnpg-backups/"
PLUGIN = "barman-cloud.cloudnative-pg.io"


def plan(env_file: Path, render: Path, stamp: str) -> dict[str, Any] | None:
    spec = yaml.safe_load(env_file.read_text())
    app, env = spec["app"], spec["env"]
    namespace = f"{app}-{env}"
    docs = [d for d in yaml.safe_load_all(render.read_text()) if d]
    kinds = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    cluster = next((d for d in docs if d["kind"] == "Cluster"), None)
    if cluster is None:
        return None
    name = cluster["metadata"]["name"]
    store = kinds.get(("ObjectStore", name))
    secret = kinds.get(("ExternalSecret", f"{name}-backup"))
    initdb = cluster["spec"].get("bootstrap", {}).get("initdb")
    path = (store or {}).get("spec", {}).get("configuration", {}).get("destinationPath", "")
    if store is None or secret is None or initdb is None or not path.startswith(BUCKET):
        return None
    prefix = path.removeprefix(BUCKET).strip("/")
    moved = f"{prefix}-rebuilt-{stamp}"

    source = {
        "apiVersion": store["apiVersion"],
        "kind": "ObjectStore",
        "metadata": {"name": f"{name}-rebuilt", "namespace": namespace},
        "spec": {"configuration": {**store["spec"]["configuration"],
                                   "destinationPath": f"{BUCKET}{moved}"}},
    }  # fmt: skip
    restored = json.loads(json.dumps(cluster))
    restored["spec"]["bootstrap"] = {
        "recovery": {"source": "origin", "database": initdb["database"], "owner": initdb["owner"]}
    }
    restored["spec"]["externalClusters"] = [{
        "name": "origin",
        "plugin": {"name": PLUGIN,
                   "parameters": {"barmanObjectName": f"{name}-rebuilt", "serverName": name}},
    }]  # fmt: skip
    labels = {
        "pod-security.kubernetes.io/enforce": "restricted",
        "pod-security.kubernetes.io/warn": "restricted",
        "easypeasyops.github.io/app": app,
        "easypeasyops.github.io/env": env,
    }
    before = [{"apiVersion": "v1", "kind": "Namespace",
               "metadata": {"name": namespace, "labels": labels}}]  # fmt: skip
    for doc in (secret, store, source, restored):
        doc["metadata"]["namespace"] = namespace
    before += [secret, store, source]
    return {
        "namespace": namespace,
        "cluster": name,
        "folder": f"{prefix}/{name}",
        "moved": f"{moved}/{name}",
        "secret": f"{name}-backup",
        "before": before,
        "manifest": restored,
        "bootstrap": cluster["spec"]["bootstrap"],
    }


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__.splitlines()[2].strip(), file=sys.stderr)
        return 2
    renders, stamp = Path(sys.argv[1]), sys.argv[2]
    for env_file in map(Path, sys.argv[3:]):
        render = renders / f"{env_file.parent.parent.name}-{env_file.stem}.yaml"
        if not render.exists():
            print(f"rebuilt-databases: no render of {env_file}: skipped", file=sys.stderr)
            continue
        if (found := plan(env_file, render, stamp)) is not None:
            print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
