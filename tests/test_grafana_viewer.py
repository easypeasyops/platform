"""Grafana's read-only login, `viewer` (PT-345).

Two halves: the script that runs beside Grafana (deploy/argocd/platform/files/grafana-viewer.py)
against a stub Grafana on 127.0.0.1, and the platform chart's render with and without
`components.grafanaViewer`. The passwords here are fakes.
"""

import base64
import json
import threading
import types
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
import yaml

from tests.test_platform import CHART, _render, _sources

SCRIPT = CHART / "files/grafana-viewer.py"
ADMIN = ("admin", "fake-admin-password")
PASSWORD = "fake-viewer-password"  # noqa: S105 (a fake)


class StubGrafana(HTTPServer):
    """The few endpoints the script uses. `user` is the viewer's account or None; `calls` the
    admin calls made, as "METHOD path"; `lookup_status` forces the lookup's answer."""

    user: dict[str, Any] | None
    calls: list[str]
    lookup_status: int | None

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.user = None
        self.calls = []
        self.lookup_status = None


class _Handler(BaseHTTPRequestHandler):
    server: StubGrafana

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _login(self) -> tuple[str, str]:
        token = self.headers["Authorization"].removeprefix("Basic ")
        login, _, password = base64.b64decode(token).decode().partition(":")
        return login, password

    def _send(self, status: int, body: object = None) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        body: dict[str, Any] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        return body

    def _admin(self) -> bool:
        if self._login() != ADMIN:
            self._send(401)
            return False
        self.server.calls.append(f"{self.command} {self.path}")
        return True

    def do_GET(self) -> None:
        user = self.server.user
        if self.path == "/api/user/orgs":
            login, password = self._login()
            if user and login == "viewer" and password == user["password"]:
                self._send(200, [{"orgId": 1, "name": "Main Org.", "role": user["role"]}])
            else:
                self._send(401)
        elif self.path == "/api/users/lookup?loginOrEmail=viewer" and self._admin():
            if self.server.lookup_status:
                self._send(self.server.lookup_status)
            elif user:
                self._send(200, {"id": user["id"]})
            else:
                self._send(404)
        else:
            self._send(404)

    def do_POST(self) -> None:
        if self.path == "/api/admin/users" and self._admin():
            body = self._body()
            assert body["login"] == "viewer"
            # A new Grafana user joins the main org with the org's default role.
            self.server.user = {"id": 7, "password": body["password"], "role": "Editor"}
            self._send(200, {"id": 7})
        else:
            self._send(404)

    def do_PUT(self) -> None:
        user = self.server.user
        if user and self.path == f"/api/admin/users/{user['id']}/password" and self._admin():
            user["password"] = self._body()["password"]
            self._send(200, {"message": "User password updated"})
        else:
            self._send(404)

    def do_PATCH(self) -> None:
        user = self.server.user
        if user and self.path == f"/api/orgs/1/users/{user['id']}" and self._admin():
            user["role"] = self._body()["role"]
            self._send(200, {"message": "Organization user updated"})
        else:
            self._send(404)


@pytest.fixture
def grafana() -> Iterator[StubGrafana]:
    server = StubGrafana()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def viewer(grafana: StubGrafana) -> Any:
    # Run from its text, not imported: an import would leave a __pycache__ in files/, which
    # the platform chart reads whole (tests/test_platform.py).
    module = types.ModuleType("grafana_viewer")
    exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), module.__dict__)  # noqa: S102
    setattr(module, "GRAFANA", f"http://127.0.0.1:{grafana.server_port}")  # noqa: B010
    return module


def test_no_user_is_created_as_a_viewer_and_then_left_alone(
    viewer: Any, grafana: StubGrafana, capsys: pytest.CaptureFixture[str]
) -> None:
    assert viewer.ensure(ADMIN, PASSWORD) == "created, role Viewer"
    assert grafana.user == {"id": 7, "password": PASSWORD, "role": "Viewer"}
    assert grafana.calls == [
        "GET /api/users/lookup?loginOrEmail=viewer",
        "POST /api/admin/users",
        "PATCH /api/orgs/1/users/7",
    ]
    grafana.calls.clear()
    # It logs in as a Viewer now: no admin call, so no reset and its sessions stay.
    assert viewer.ensure(ADMIN, PASSWORD) == ""
    assert grafana.calls == []
    out = capsys.readouterr()
    assert PASSWORD not in out.out + out.err


def test_a_user_with_another_password_gets_its_password_reset(
    viewer: Any, grafana: StubGrafana
) -> None:
    grafana.user = {"id": 3, "password": "fake-old-password", "role": "Viewer"}
    assert viewer.ensure(ADMIN, PASSWORD) == "password reset, role Viewer"
    assert grafana.user == {"id": 3, "password": PASSWORD, "role": "Viewer"}
    assert "PUT /api/admin/users/3/password" in grafana.calls
    assert not [c for c in grafana.calls if c.startswith("POST")]


def test_a_user_with_another_role_is_fixed_to_viewer(viewer: Any, grafana: StubGrafana) -> None:
    grafana.user = {"id": 3, "password": PASSWORD, "role": "Editor"}
    assert viewer.ensure(ADMIN, PASSWORD).endswith("role Viewer")
    assert grafana.user["role"] == "Viewer"
    assert "PATCH /api/orgs/1/users/3" in grafana.calls
    assert viewer.ensure(ADMIN, PASSWORD) == ""


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_lookup_that_is_neither_found_nor_missing_raises_without_the_password(
    viewer: Any, grafana: StubGrafana, status: int
) -> None:
    grafana.lookup_status = status
    with pytest.raises(RuntimeError, match=f"answered {status}") as e:
        viewer.ensure(ADMIN, PASSWORD)
    assert PASSWORD not in str(e.value)
    assert grafana.user is None


# ---- the chart's render


def _monitoring(*sets: str) -> dict[str, Any]:
    (app,) = [a for a in _render(*sets) if a["metadata"]["name"] == "monitoring"]
    return app


def _chart_values(app: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = _sources(app)[0]["helm"].get("valuesObject") or {}
    return values


def _secret_files(app: dict[str, Any]) -> str:
    """The `directory.include` of the source that syncs deploy/secrets."""
    (source,) = [s for s in _sources(app) if s.get("path") == "deploy/secrets"]
    include: str = source["directory"]["include"]
    return include


def test_the_viewer_is_off_by_default_in_the_render() -> None:
    app = _monitoring()
    assert "grafana-viewer.yaml" not in _secret_files(app)
    assert "extraContainers" not in _chart_values(app).get("grafana", {})


def test_the_viewer_container_comes_with_its_password_when_on() -> None:
    app = _monitoring("components.grafanaViewer=true")
    assert "grafana-viewer.yaml" in _secret_files(app)
    # Grafana's chart takes extraContainers as a string, and runs it through its tpl.
    containers = yaml.safe_load(_chart_values(app)["grafana"]["extraContainers"])
    (container,) = containers
    assert container["name"] == "grafana-viewer"
    assert container["command"][:2] == ["python", "-c"]
    assert container["command"][-1] == SCRIPT.read_text()
    env = {e["name"]: e["valueFrom"]["secretKeyRef"] for e in container["env"] if "valueFrom" in e}
    # Optional: a pod never waits on the Secret; without it the container idles.
    assert env["VIEWER_PASSWORD"] == {"name": "grafana-viewer", "key": "password", "optional": True}
    assert env["GF_ADMIN_USER"]["name"] == "grafana-admin"
    assert env["GF_ADMIN_PASSWORD"] == {"name": "grafana-admin", "key": "admin-password"}


def test_the_viewer_and_the_tempo_datasource_merge() -> None:
    app = _monitoring("components.grafanaViewer=true", "components.traces=true")
    grafana = _chart_values(app)["grafana"]
    assert "extraContainers" in grafana
    (datasource,) = grafana["datasources"]["tempo.yaml"]["datasources"]
    assert datasource["name"] == "Tempo"
