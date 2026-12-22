"""servicemonitor's pods ready against desired (PT-359): its REPLICAS queries count Argo
Rollouts and CloudNativePG databases as well as Deployments and StatefulSets.

The tool's own tests answer each query by its key, so what a query counts shows only when
PromQL runs it: promtool runs the queries, taken from the app, on series shaped as the
cluster's scrapes give them.
"""

import functools
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_alerting import PROMETHEUS_IMAGE, _docker

ROOT = Path(__file__).resolve().parent.parent
KEYS = ("ready", "desired", "short", "none")

Series = dict[str, str]  # series -> its values, one every 15 s
Counts = dict[str, int]  # namespace -> what a query answers for it


@functools.cache
def _queries() -> dict[str, str]:
    """The app's own, from its own environment."""
    code = "import json; from app import status; print(json.dumps(status.REPLICAS))"
    result = subprocess.run(
        [
            "uv",
            "run",
            "--frozen",
            "--directory",
            str(ROOT / "tools/servicemonitor"),
            "python",
            "-c",
            code,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    queries: dict[str, str] = json.loads(result.stdout)
    return queries


def _series(metric: str, **labels: str) -> str:
    return metric + "{" + ",".join(f'{key}="{value}"' for key, value in labels.items()) + "}"


def _workload(kind: str, ns: str, name: str, desired: str, ready: str) -> Series:
    """A Deployment or a StatefulSet."""
    labels = {"job": "kube-state-metrics", "namespace": ns, "instance": "a", kind: name}
    ready_metric = f"kube_{kind}_status_replicas_ready"
    return {
        _series(f"kube_{kind}_spec_replicas" if kind == "deployment" else f"kube_{kind}_replicas",
                **labels): desired,
        _series(ready_metric, **labels): ready,
    }  # fmt: skip


def _rollout(ns: str, name: str, desired: str, available: str, scrape: str = "a") -> Series:
    # The controller's own namespace is `namespace`; the Rollout's is kept as exported_namespace.
    labels = {
        "job": "argo-rollouts",
        "namespace": "argo-rollouts",
        "instance": scrape,
        "pod": f"argo-rollouts-{scrape}",
        "exported_namespace": ns,
        "name": name,
    }
    return {
        _series("rollout_info_replicas_desired", **labels): desired,
        _series("rollout_info_replicas_available", **labels): available,
    }


def _database(ns: str, cluster: str, wanted: str, scrape: str = "a", **annotation: str) -> Series:
    """The Cluster, without its pods: kube-state-metrics' custom resource series, under its
    own pod's labels (deploy/kind/monitoring-values.yaml)."""
    labels = {
        "job": "kube-state-metrics",
        "namespace": "monitoring",
        "instance": scrape,
        "pod": f"kube-state-metrics-{scrape}",
        "exported_namespace": ns,
        "cluster": cluster,
        **annotation,
    }
    return {_series("cnpg_cluster_spec_instances", **labels): wanted}


def _pod(
    ns: str,
    pod: str,
    owner: str,
    ready: int = 1,
    lasts: str = "x40",  # "x19 stale": the pod is gone at 5m
    owner_kind: str = "Cluster",
    scrape: str = "a",
) -> Series:
    # `namespace` and `pod` are the pod's own: two kube-state-metrics differ in `instance`.
    labels = {"job": "kube-state-metrics", "namespace": ns, "pod": pod, "instance": scrape}
    return {
        _series("kube_pod_owner", **labels, owner_kind=owner_kind, owner_name=owner): f"1{lasts}",
        _series("kube_pod_status_ready", **labels, condition="true"): f"{ready}{lasts}",
        _series("kube_pod_status_ready", **labels, condition="false"): f"{1 - ready}{lasts}",
    }


def _at(
    time: str,
    ready: Counts,
    desired: Counts,
    short: Counts | None = None,
    none: Counts | None = None,
) -> list[dict[str, Any]]:
    """The four queries at `time`. A namespace left out has 0, as the app reads it, so a
    sample of 0 and no sample are the same (`!= 0`)."""
    expected = {"ready": ready, "desired": desired, "short": short or {}, "none": none or {}}
    return [
        {
            "expr": f"({_queries()[key]}) != 0",
            "eval_time": time,
            "exp_samples": [
                {"labels": f'{{namespace="{ns}"}}', "value": value}
                for ns, value in expected[key].items()
            ],
        }
        for key in KEYS
    ]


def _group(name: str, series: list[Series], *checks: list[dict[str, Any]]) -> dict[str, Any]:
    merged = {key: values for part in series for key, values in part.items()}
    return {
        "name": name,
        "interval": "15s",
        "input_series": [{"series": s, "values": v} for s, v in merged.items()],
        "promql_expr_test": [check for at in checks for check in at],
    }


def _doubled() -> list[Series]:
    """Everything twice: two kube-state-metrics pods, two Argo Rollouts controllers."""
    return [
        part
        for scrape in ("a", "b")
        for part in (
            _database("shop", "shop-db", "2x40", scrape),
            _pod("shop", "shop-db-1", "shop-db", scrape=scrape),
            _pod("shop", "shop-db-2", "shop-db", ready=0, scrape=scrape),
            _rollout("shop", "web", "2x40", "1x40", scrape),
            _database("blog", "blog-db", "1x40", scrape),
            _pod("blog", "blog-db-1", "blog-db", ready=0, scrape=scrape),
            _rollout("blog", "web", "2x40", "0x40", scrape),
        )
    ]


def _scenarios() -> dict[str, Any]:
    # "1x40" is 41 samples, 0 to 10m. "2x19 0x20": 2 until 4m45s, 0 from 5m. A range is
    # open on the left, so short at 5m first counts from 5m45s.
    groups = [
        _group(
            "a Rollout and a database in one namespace",
            [
                _rollout("shop", "web", "2x40", "2x40"),
                _database("shop", "shop-db", "1x40"),
                _pod("shop", "shop-db-1", "shop-db"),
                # The app's own pod: not a database's.
                _pod("shop", "web-6f9c-x2kqp", "web-6f9c", owner_kind="ReplicaSet"),
            ],
            _at("2m", ready={"shop": 3}, desired={"shop": 3}),
        ),
        _group(
            "a Rollout with none available is none at once, in the app's namespace",
            [
                _rollout("shop", "web", "2x40", "2x19 0x20"),
                # The controller itself: all argo-rollouts has.
                _workload("deployment", "argo-rollouts", "argo-rollouts", "1x40", "1x40"),
            ],
            _at("4m", ready={"shop": 2, "argo-rollouts": 1},
                desired={"shop": 2, "argo-rollouts": 1}),
            _at("5m", ready={"argo-rollouts": 1}, desired={"shop": 2, "argo-rollouts": 1},
                none={"shop": 1}),
            _at("6m15s", ready={"argo-rollouts": 1}, desired={"shop": 2, "argo-rollouts": 1},
                short={"shop": 1}, none={"shop": 1}),
        ),
        _group(
            "a Rollout one short is short after a minute, not before",
            [
                _rollout("shop", "web", "2x40", "2x19 1x20"),
                _rollout("blog", "web", "2x40", "2x19 1x1 2x18"),  # short for 30 s
            ],
            _at("5m15s", ready={"shop": 1, "blog": 1}, desired={"shop": 2, "blog": 2}),
            _at("6m15s", ready={"shop": 1, "blog": 2}, desired={"shop": 2, "blog": 2},
                short={"shop": 1}),
        ),
        _group(
            "a database with one of two pods gone",
            [
                _database("shop", "shop-db", "2x40"),
                _pod("shop", "shop-db-1", "shop-db"),
                _pod("shop", "shop-db-2", "shop-db", lasts="x19 stale"),
            ],
            _at("4m", ready={"shop": 2}, desired={"shop": 2}),
            _at("5m15s", ready={"shop": 1}, desired={"shop": 2}),
            _at("6m15s", ready={"shop": 1}, desired={"shop": 2}, short={"shop": 1}),
        ),
        _group(
            "a database with no pod at all",
            [_database("shop", "shop-db", "1x40")],
            _at("2m", ready={}, desired={"shop": 1}, short={"shop": 1}, none={"shop": 1}),
        ),
        _group(
            "a pod that isn't ready, with the same names in another namespace ready",
            [
                _database("shop-prod", "shop-db", "1x40"),
                _pod("shop-prod", "shop-db-1", "shop-db"),
                _database("shop-staging", "shop-db", "1x40"),
                _pod("shop-staging", "shop-db-1", "shop-db", ready=0),
            ],
            _at("2m", ready={"shop-prod": 1}, desired={"shop-prod": 1, "shop-staging": 1},
                short={"shop-staging": 1}, none={"shop-staging": 1}),
        ),
        _group(
            "a hibernated database counts nowhere",
            [
                _database("asleep", "shop-db", "1x40", hibernation="on"),
                _database("awake", "shop-db", "1x40", hibernation="off"),
                _pod("awake", "shop-db-1", "shop-db"),
            ],
            _at("2m", ready={"awake": 1}, desired={"awake": 1}),
        ),
        _group(
            "two scrapes of each count once",
            _doubled(),
            _at("2m", ready={"shop": 2}, desired={"shop": 4, "blog": 3},
                short={"shop": 2, "blog": 2}, none={"blog": 2}),
        ),
        _group(
            "Deployments and StatefulSets count as before",
            [
                _workload("deployment", "shop", "api", "3x40", "3x40"),
                _workload("statefulset", "shop", "redis", "1x40", "1x40"),
                _workload("deployment", "blog", "api", "2x40", "1x40"),
                _workload("statefulset", "blog", "redis", "1x40", "0x40"),
            ],
            _at("2m", ready={"shop": 4, "blog": 1}, desired={"shop": 4, "blog": 3},
                short={"blog": 2}, none={"blog": 1}),
        ),
        _group(
            "one name for a workload of each kind",
            [
                _workload("deployment", "shop", "web", "1x40", "1x40"),
                _workload("statefulset", "shop", "web", "1x40", "1x40"),
                _rollout("shop", "web", "1x40", "1x40"),
                _database("shop", "web", "1x40"),
                _pod("shop", "web-1", "web"),
            ],
            _at("2m", ready={"shop": 4}, desired={"shop": 4}),
        ),
    ]  # fmt: skip
    # The step of the queries' 1m subquery, as Prometheus's on the cluster.
    return {"evaluation_interval": "15s", "tests": groups}


def _scenario_queries() -> dict[str, str]:
    """The queries the scenarios run, so that building them is checked without Docker too."""
    exprs = [check["expr"] for check in _scenarios()["tests"][0]["promql_expr_test"]]
    return dict(zip(KEYS, exprs, strict=True))


ROLLOUT_WANTED = "rollout_info_replicas_desired"
ROLLOUT_READY = "rollout_info_replicas_available"
DATABASE_WANTED = "cnpg_cluster_spec_instances"
DATABASE_READY = ("kube_pod_owner", "kube_pod_status_ready")


@pytest.mark.parametrize(
    ("key", "metrics"),
    [
        ("ready", (ROLLOUT_READY, *DATABASE_READY)),
        ("desired", (ROLLOUT_WANTED, DATABASE_WANTED)),
        ("short", (ROLLOUT_WANTED, ROLLOUT_READY, DATABASE_WANTED, *DATABASE_READY)),
        ("none", (ROLLOUT_WANTED, ROLLOUT_READY, DATABASE_WANTED, *DATABASE_READY)),
    ],
)
def test_the_queries_count_rollouts_and_databases(key: str, metrics: tuple[str, ...]) -> None:
    query = _scenario_queries()[key]
    missing = [metric for metric in metrics if metric not in query]
    assert not missing, f"`{key}` doesn't read {missing}: {query}"


@pytest.mark.parametrize("key", ["desired", "short", "none"])
def test_the_queries_leave_hibernated_databases_out(key: str) -> None:
    query = _scenario_queries()[key]
    assert re.search(r'hibernation\s*!?=\s*"on"', query), (
        f"`{key}` counts a hibernated database: {query}"
    )


@pytest.mark.integration
def test_the_queries_count_each_workload_once(tmp_path: Path) -> None:
    _docker()
    (tmp_path / "replicas_test.yaml").write_text(yaml.safe_dump(_scenarios(), sort_keys=False))
    tmp_path.chmod(0o755)  # the promtool container runs as nobody
    (tmp_path / "replicas_test.yaml").chmod(0o644)
    result = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{tmp_path}:/t:ro", "--entrypoint", "promtool",
         PROMETHEUS_IMAGE, "test", "rules", "/t/replicas_test.yaml"],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
