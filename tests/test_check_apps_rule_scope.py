"""scripts/check-apps.py step 9 (PT-336): an app's alert rules are scoped to the app's namespaces.

A rule whose selectors carry no `namespace` matcher limiting them to the app's own namespaces
sees every app's series, so another app's outage can fire it (or hide in it). Step 9 only
warns (`::warning::`), it never adds to `errors`. Scoped means a `namespace` matcher that is
`=` a namespace of the app, or `=~` a regex starting `<app>-` with no top-level `|` that fully
matches one of the app's namespaces and none of the others. `platform:` series are cluster-wide
by design and exempt.
"""

import importlib.util
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location("check_apps", ROOT / "scripts/check-apps.py")
assert _spec
assert _spec.loader
check_apps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_apps)

APP = "shortly"
OWN = {"shortly-prod", "shortly-staging"}
OTHERS = {"dbcanary-ops", "deploybot-ops", "oncall-drill-staging", "servicemonitor-ops"}

BACKUP = (
    "time() - max by (namespace) "
    "(barman_cloud_cloudnative_pg_io_last_available_backup_timestamp) > 2 * 3600"
)
READYZ = (
    'sum by (namespace) (rate(http_requests_total{route="/readyz", status="503"}[5m])) '
    '/ sum by (namespace) (rate(http_requests_total{route="/readyz"}[5m])) > 0.5'
)
SHED = "sum by (namespace, reason) (rate(load_shed_total[5m])) > 0"
UP = 'sum(up{job="shortly"}) == 0 or absent(up{job="shortly"})'
SLO = 'slo:sli_error:ratio_rate1h{slo="redirect-availability"} > 0.0144'
BRACES = 'rate(http_requests_total{method="GET", route="/{code}"}[5m])'
CLEANUP = (
    "(time() - max by (namespace) "
    '(kube_cronjob_status_last_successful_time{cronjob="shortly-cleanup", '
    'namespace=~"shortly-.*"}) > 3 * 3600) unless on () platform:slept_last_3h == 1'
)


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    errors = list(check_apps.errors)
    check_apps.errors.clear()
    yield
    check_apps.errors[:] = errors


def _selectors(expr: str) -> list[str]:
    found: list[str] = check_apps.unscoped_selectors(expr, APP, OWN, OTHERS)
    return found


@pytest.mark.parametrize(
    ("expr", "names"),
    [
        (BACKUP, ["barman_cloud_cloudnative_pg_io_last_available_backup_timestamp"]),
        (READYZ, ["http_requests_total"]),
        (SHED, ["load_shed_total"]),
        (UP, ["up"]),
        (SLO, ["slo:sli_error:ratio_rate1h"]),
        (BRACES, ["http_requests_total"]),
    ],
)
def test_a_selector_without_a_namespace_matcher_is_flagged_once_by_name(
    expr: str, names: list[str]
) -> None:
    assert _selectors(expr) == names


def test_flagged_selectors_come_in_order_of_appearance() -> None:
    expr = 'rate(b_total[5m]) / rate(a_total{namespace="shortly-prod"}[5m]) + c_total'
    assert _selectors(expr) == ["b_total", "c_total"]


def test_a_nameless_selector_is_returned_as_its_braces_text() -> None:
    assert _selectors('{job="shortly"}') == ['{job="shortly"}']


def _scope(expr: str, matcher: str) -> str:
    """Add `matcher` to every selector of the shape the cases above use."""
    return (
        expr.replace("{route=", "{" + matcher + ", route=")
        .replace("{method=", "{" + matcher + ", method=")
        .replace("{job=", "{" + matcher + ", job=")
        .replace("{slo=", "{" + matcher + ", slo=")
        .replace("load_shed_total[", "load_shed_total{" + matcher + "}[")
        .replace(
            "(barman_cloud_cloudnative_pg_io_last_available_backup_timestamp)",
            "(barman_cloud_cloudnative_pg_io_last_available_backup_timestamp{" + matcher + "})",
        )
    )


@pytest.mark.parametrize(
    "matcher",
    [
        'namespace=~"shortly-.*"',
        'namespace=~"shortly-(prod|staging)"',
        'namespace="shortly-prod"',
    ],
)
@pytest.mark.parametrize("expr", [BACKUP, READYZ, SHED, UP, SLO, BRACES])
def test_the_same_expression_with_a_scoping_matcher_is_clean(expr: str, matcher: str) -> None:
    scoped = _scope(expr, matcher)
    assert matcher in scoped
    assert _selectors(scoped) == []


def test_only_the_platform_series_lacking_a_matcher_is_exempt() -> None:
    assert _selectors(CLEANUP) == []


def test_a_platform_series_is_exempt_on_its_own() -> None:
    assert _selectors("platform:slept_last_3h == 1") == []


@pytest.mark.parametrize(
    "matcher",
    [
        'namespace!="shortly-prod"',
        'namespace!~"shortly-.*"',
        'namespace=~".+"',
        'namespace=~".*-prod"',
        'namespace=~"shortly-.*|dbcanary-ops"',
        'namespace="dbcanary-ops"',
        'job="shortly"',
        'namespace=~"shortly-dev"',
    ],
)
def test_a_matcher_that_does_not_limit_to_the_apps_namespaces_is_unscoped(matcher: str) -> None:
    assert _selectors("up{" + matcher + "}") == ["up"]


def _rule_doc() -> dict[str, Any]:
    return {
        "apiVersion": "monitoring.coreos.com/v1",
        "kind": "PrometheusRule",
        "metadata": {"name": "shortly"},
        "spec": {
            "groups": [
                {
                    "name": "shortly",
                    "rules": [
                        {
                            "alert": "Scoped",
                            "expr": 'up{namespace=~"shortly-.*"} == 0',
                        },
                        {"alert": "Loose", "expr": SHED},
                        {"record": "loose:ratio", "expr": "sum(rate(http_requests_total[5m]))"},
                    ],
                }
            ]
        },
    }


def test_warn_unscoped_rules_warns_once_per_unscoped_rule_and_adds_no_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    deployment = {"kind": "Deployment", "metadata": {"name": "shortly"}, "spec": {}}
    messages = check_apps.warn_unscoped_rules(
        "apps/shortly/prod", APP, [deployment, _rule_doc()], OWN, OTHERS
    )

    assert len(messages) == 2
    loose, record = messages
    assert "apps/shortly/prod" in loose
    assert "Loose" in loose
    assert "load_shed_total" in loose
    assert "loose:ratio" in record
    assert "http_requests_total" in record
    assert not any("Scoped" in m for m in messages)
    err = capsys.readouterr().err
    assert err.count("::warning::") == 2
    assert f"::warning::{loose}" in err
    assert f"::warning::{record}" in err
    assert check_apps.errors == []


def test_warn_unscoped_rules_ignores_other_kinds(capsys: pytest.CaptureFixture[str]) -> None:
    deployment = {"kind": "Deployment", "metadata": {"name": "shortly"}, "spec": {}}
    assert check_apps.warn_unscoped_rules("apps/shortly/prod", APP, [deployment], OWN, OTHERS) == []
    assert capsys.readouterr().err == ""
