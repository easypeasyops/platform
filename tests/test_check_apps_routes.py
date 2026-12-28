"""scripts/check-apps.py step 8 (PT-298): every app environment is in Alertmanager's `apps` routes.

An app whose namespace no route names has its alerts kept in Alertmanager, and nobody hears
(the three routes of deploy/kind/monitoring-values.yaml, read as they are, so a route edit
shows here). An app without its Slack channels yet says so in apps/unrouted-apps.yaml; one
listed there that the routes name is stale; an ops environment is never routed. The other way
round, a route naming an app that isn't under apps/ is an error (PT-355).

PT-298's Done-when, "a complete app, one missing its route and one missing its probe", is
covered across two files: the route cases are here, the probe case is test_front_door.py's
test_an_apps_hostname_is_probed_on_the_listener_its_route_names (check-apps step 7).
"""

import importlib.util
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
VALUES = "deploy/kind/monitoring-values.yaml"
WHY = "no Slack channels yet"

_spec = importlib.util.spec_from_file_location("check_apps", ROOT / "scripts/check-apps.py")
assert _spec
assert _spec.loader
check_apps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_apps)


@pytest.fixture(scope="module")
def routes() -> list[dict[str, Any]]:
    values: dict[str, Any] = yaml.safe_load((ROOT / VALUES).read_text())
    found: list[dict[str, Any]] = values["alertmanager"]["config"]["route"]["routes"]
    return found


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    errors, app_envs = list(check_apps.errors), dict(check_apps.app_envs)
    check_apps.errors.clear()
    check_apps.app_envs.clear()
    yield
    check_apps.errors[:] = errors
    check_apps.app_envs.clear()
    check_apps.app_envs.update(app_envs)


def _check(
    routes: list[dict[str, Any]], envs: dict[str, tuple[str, str]], unrouted: dict[str, str]
) -> list[str]:
    check_apps.app_envs.update(envs)
    check_apps.check_routes(routes, unrouted)
    return list(check_apps.errors)


def test_a_complete_app_is_in_every_apps_route(routes: list[dict[str, Any]]) -> None:
    envs = {
        "apps/shortly/envs/staging.yaml": ("shortly", "staging"),
        "apps/shortly/envs/prod.yaml": ("shortly", "prod"),
    }
    assert _check(routes, envs, {}) == []


def test_an_app_missing_from_the_routes_is_an_error(routes: list[dict[str, Any]]) -> None:
    where = "apps/shop/envs/staging.yaml"
    n = len([r for r in routes if r["receiver"] == "apps"])
    assert _check(routes, {where: ("shop", "staging")}, {}) == [
        f"{VALUES}: shop-staging ({where}) is in 0 of the {n} `apps` routes: add shop to each, "
        "or to unroutedApps in apps/unrouted-apps.yaml with why"
    ]


def test_an_ops_environment_needs_no_route(routes: list[dict[str, Any]]) -> None:
    envs = {"apps/dbcanary/envs/ops.yaml": ("dbcanary", "ops")}
    assert _check(routes, envs, {}) == []


def test_an_unrouted_app_with_a_reason_is_skipped(routes: list[dict[str, Any]]) -> None:
    envs = {"apps/shop/envs/staging.yaml": ("shop", "staging")}
    assert _check(routes, envs, {"shop": WHY}) == []


@pytest.mark.parametrize("why", ["", None])
def test_an_unrouted_app_without_why_is_an_error(routes: list[dict[str, Any]], why: Any) -> None:
    envs = {"apps/shop/envs/staging.yaml": ("shop", "staging")}
    assert _check(routes, envs, {"shop": why}) == [
        "apps/unrouted-apps.yaml: unroutedApps has shop without why"
    ]


def test_an_unrouted_app_the_routes_name_is_stale(routes: list[dict[str, Any]]) -> None:
    envs = {"apps/shortly/envs/staging.yaml": ("shortly", "staging")}
    assert _check(routes, envs, {"shortly": WHY}) == [
        f"apps/unrouted-apps.yaml: unroutedApps has shortly, but the `apps` routes in {VALUES} "
        "name shortly-staging"
    ]


GONE = [
    'namespace =~ "(gone|shortly)-(prod|staging)"',
    'name =~ "(gone|shortly)-(prod|staging)"',
    'namespace = "gone-prod"',
]


@pytest.mark.parametrize("matcher", GONE)
def test_a_route_for_an_app_that_is_gone_is_an_error(matcher: str) -> None:
    routes = [{"receiver": "apps", "matchers": [matcher, 'severity =~ "page|ticket"']}]
    assert _check(routes, {}, {}) == [
        f"{VALUES}: an `apps` route names gone, which has no apps/gone/envs: take it out of every "
        "`apps` route"
    ]


def test_an_app_gone_from_every_route_is_one_error() -> None:
    routes = [{"receiver": "apps", "matchers": [matcher]} for matcher in GONE]
    assert len(_check(routes, {}, {})) == 1


def test_the_routes_name_only_apps_that_exist(routes: list[dict[str, Any]]) -> None:
    assert _check(routes, {}, {}) == []
