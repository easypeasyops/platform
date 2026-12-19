"""Grafana's read-only login, `viewer` (PT-345): a container beside Grafana, in its pod.

Grafana's database is an emptyDir, so every new pod starts without the user. This checks
once a minute that `viewer` logs in with the store's password (grafana-viewer) as a Viewer,
and if not creates it or resets its password and role, through Grafana's API as admin.
A user that already works is left alone: no reset, so its sessions stay. Standard library
only (the dashboard sidecar's image). Never prints a password.
"""

import base64
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any

GRAFANA = os.environ.get("GRAFANA_URL", "http://localhost:3000")
LOGIN = "viewer"


def call(method: str, path: str, auth: tuple[str, str], body: object = None) -> tuple[int, Any]:
    """Grafana's status and JSON body; an HTTP error is a status, a refused connection raises."""
    token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310 (GRAFANA_URL: http://localhost)
        GRAFANA + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, None


def ensure(admin: tuple[str, str], password: str) -> str:
    """Make `viewer` log in with `password` as a Viewer of org 1; what was done, or ""."""
    status, orgs = call("GET", "/api/user/orgs", (LOGIN, password))
    if status == 200 and [o["role"] for o in orgs if o["orgId"] == 1] == ["Viewer"]:
        return ""
    status, user = call("GET", f"/api/users/lookup?loginOrEmail={LOGIN}", admin)
    if status not in (200, 404):
        raise RuntimeError(f"viewer: Grafana answered {status} (lookup)")
    if status == 404:
        status, user = call(
            "POST", "/api/admin/users", admin, {"login": LOGIN, "name": LOGIN, "password": password}
        )
        done = "created"
    else:
        status, _ = call(
            "PUT", f"/api/admin/users/{user['id']}/password", admin, {"password": password}
        )
        done = "password reset"
    if status != 200:
        raise RuntimeError(f"viewer: Grafana answered {status} ({done})")
    status, _ = call("PATCH", f"/api/orgs/1/users/{user['id']}", admin, {"role": "Viewer"})
    if status != 200:
        raise RuntimeError(f"viewer: Grafana answered {status} (role)")
    return f"{done}, role Viewer"


def main() -> None:
    password = os.environ.get("VIEWER_PASSWORD", "")
    admin = (os.environ["GF_ADMIN_USER"], os.environ["GF_ADMIN_PASSWORD"])
    if not password:
        print("viewer: no password in Secret grafana-viewer; nothing to do until a restart")
    while password:
        try:
            done = ensure(admin, password)
            if done:
                print(f"viewer: {done}", flush=True)
        except (OSError, RuntimeError) as e:  # Grafana still starting, or refused
            print(f"viewer: {e}", flush=True)
        time.sleep(60)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
