"""For every test: the Platform Radar's scores file (app/radar.py) answered from
tests/fixtures/scores.json, as raw.githubusercontent.com served it from main on
2026-11-16, and the Skills tab's catalog (app/skills.py) from tests/fixtures/catalog.json,
scripts/gen_skill_catalog.py's output on 2026-12-10, never fetched from GitHub. And the
environments' and the Graph tab's queries, from recordings, and its network policies
(app/netpol.py), none unless a test adds some."""

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import changes, environments, graph, groups, history, netpol, radar, refresh, skills


@pytest.fixture
def uncached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every load reads its sources again and waits for them, as if each cached answer had
    expired and its background read (app/refresh.py) had already landed."""

    async def read_now(source: str, cache: Any, ttl: float, read: Any) -> Any:
        return await read()

    monkeypatch.setattr(refresh, "cached", read_now)


class GitHub:
    """Answers a file's URL with `body` (the fixture's), or `status` with no body. A test
    changes either."""

    def __init__(self, fixture: str = "scores.json") -> None:
        self.body: Any = json.loads((Path(__file__).parent / "fixtures" / fixture).read_text())
        self.status = 200
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, text="404: Not Found")
        if isinstance(self.body, str):
            return httpx.Response(200, text=self.body)
        return httpx.Response(200, json=self.body)


@pytest.fixture(autouse=True)
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    github = GitHub()
    monkeypatch.setattr(radar, "transport", httpx.MockTransport(github))
    monkeypatch.setattr(radar, "_cache", None)
    yield github


@pytest.fixture(autouse=True)
def merges(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    """GitHub's search for merged pull requests (app/history.py): tests/fixtures/merges.json,
    written for the tests in the API's shape, a person's merge and the on-call agent's."""
    github = GitHub("merges.json")
    monkeypatch.setattr(history, "transport", httpx.MockTransport(github))
    yield github


@pytest.fixture(autouse=True)
def catalog(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    github = GitHub("catalog.json")
    monkeypatch.setattr(skills, "transport", httpx.MockTransport(github))
    monkeypatch.setattr(skills, "_cache", None)
    yield github


class Prometheus:
    """The Overview's environments (app/environments.py): its two queries answered from
    tests/fixtures/environments.json, recorded from the laptop cluster on 2026-11-17. A
    test changes `bodies`, or names a query (images, applications) in `down`."""

    def __init__(self) -> None:
        recording = json.loads((Path(__file__).parent / "fixtures/environments.json").read_text())
        self.bodies: dict[str, Any] = recording
        self.down: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        name = {environments.IMAGES: "images", environments.APPLICATIONS: "applications"}[query]
        if name in self.down:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json=self.bodies[name])


@pytest.fixture(autouse=True)
def env_prometheus(monkeypatch: pytest.MonkeyPatch) -> Iterator[Prometheus]:
    prometheus = Prometheus()
    monkeypatch.setattr(environments, "transport", httpx.MockTransport(prometheus))
    monkeypatch.setattr(environments, "_cache", None)
    yield prometheus


class GraphPrometheus:
    """The Graph tab's queries (app/graph.py), answered from tests/fixtures/graph.json,
    recorded from the laptop cluster on 2026-11-30 (the memory and SLO rules ones, and
    PT-129's route objects, EndpointSlices and healthy endpoints, on 2026-12-01, matched to
    that recording's pods). A test changes `bodies`, or names a query in `down`."""

    def __init__(self) -> None:
        self.bodies: dict[str, Any] = json.loads(
            (Path(__file__).parent / "fixtures/graph.json").read_text()
        )
        self.down: set[str] = set()

    def series(self, name: str) -> list[dict[str, Any]]:
        return self.bodies[name]["data"]["result"]  # type: ignore[no-any-return]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = {q: n for n, q in graph.QUERIES.items()}[request.url.params["query"]]
        if name in self.down:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json=self.bodies[name])


@pytest.fixture(autouse=True)
def graph_prometheus(monkeypatch: pytest.MonkeyPatch) -> Iterator[GraphPrometheus]:
    prometheus = GraphPrometheus()
    monkeypatch.setattr(graph, "transport", httpx.MockTransport(prometheus))
    monkeypatch.setattr(graph, "_cache", None)
    yield prometheus


class Policies:
    """app/netpol.py's sources: the API's NetworkPolicies and namespaces, and Prometheus's
    kube_pod_labels. A test sets `policies`, `namespaces` ({name: labels}) and `pods`
    (kube_pod_labels' series), or names a source (networkpolicies, pods) in `down`."""

    def __init__(self) -> None:
        self.policies: list[dict[str, Any]] = []
        self.namespaces: dict[str, dict[str, str]] = {}
        self.pods: list[dict[str, Any]] = []
        self.down: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        source = "pods" if request.url.path == "/api/v1/query" else "networkpolicies"
        if source in self.down:
            raise httpx.ConnectError("connection refused")
        if source == "pods":
            return httpx.Response(200, json={"data": {"result": self.pods}})
        if request.url.path == "/api/v1/namespaces":
            items = [{"metadata": {"name": n, "labels": ls}} for n, ls in self.namespaces.items()]
            return httpx.Response(200, json={"items": items})
        return httpx.Response(200, json={"items": self.policies})


@pytest.fixture(autouse=True)
def policies(monkeypatch: pytest.MonkeyPatch) -> Iterator[Policies]:
    fake = Policies()
    monkeypatch.setattr(netpol, "transport", httpx.MockTransport(fake))
    monkeypatch.setattr(netpol, "_cache", None)
    yield fake


class ArgoCD:
    """app/changes.py's queries: Argo CD's Applications, its metrics' scrapes and its sync
    counters over the day before a problem. A test sets `applications` ({name: namespace}),
    `scrapes` (times) and `syncs` ({(application, phase): {time: count}}), or `down`."""

    def __init__(self) -> None:
        self.applications: dict[str, str] = {}
        self.scrapes: list[int] = []
        self.syncs: dict[tuple[str, str], dict[int, int]] = {}
        self.down = False
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused")
        query = request.url.params["query"]
        end = datetime.fromisoformat(request.url.params["time"]).timestamp()

        def samples(points: dict[int, int]) -> list[list[Any]]:
            return [[t, str(v)] for t, v in points.items() if end - 86400 < t <= end]

        if "=null" in query:  # a label's value is a string: Prometheus refuses the query
            return httpx.Response(400, json={"status": "error"})
        if "argocd_app_info" in query:
            found = [
                {"metric": {"name": name}, "value": [end, "1"]}
                for name, namespace in self.applications.items()
                if f'"{namespace}"' in query
            ]
        elif query.startswith("up{"):
            found = [{"metric": {}, "values": samples(dict.fromkeys(self.scrapes, 1))}]
        else:
            names = query.split('name=~"')[1].split('"')[0].split("|")
            found = [
                {"metric": {"name": name, "phase": phase}, "values": samples(points)}
                for (name, phase), points in self.syncs.items()
                if name in names and samples(points)
            ]
        return httpx.Response(200, json={"data": {"result": found}})


@pytest.fixture(autouse=True)
def argocd(monkeypatch: pytest.MonkeyPatch) -> Iterator[ArgoCD]:
    fake = ArgoCD()
    monkeypatch.setattr(changes, "transport", httpx.MockTransport(fake))
    monkeypatch.setattr(changes, "_cache", {})
    yield fake


class Scrapes:
    """app/groups.py's query: the times Prometheus scraped itself. None unless a test sets
    `times`, or `down`."""

    def __init__(self) -> None:
        self.times: list[int] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused")
        series = {"metric": {}, "values": [[t, "1"] for t in self.times]}
        return httpx.Response(200, json={"data": {"result": [series]}})


@pytest.fixture(autouse=True)
def scrapes(monkeypatch: pytest.MonkeyPatch) -> Iterator[Scrapes]:
    fake = Scrapes()
    monkeypatch.setattr(groups, "transport", httpx.MockTransport(fake))
    monkeypatch.setattr(groups, "_cache", None)
    yield fake
