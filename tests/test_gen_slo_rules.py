"""scripts/gen_slo_rules.py's burn-rate alerts: with `min_ticket_events` in the spec, a ticket
needs that many requests in its long window and a page doesn't (a real incident on a quiet
service still pages); without it, no alert counts requests.

PT-336: when the SLI's selector carries a `namespace` matcher (`=` or `=~`), the generator copies
it verbatim after `slo="..."` into every read of a recorded `slo:*` series (burn alerts and the
error-budget record), so two apps whose SLOs share a name don't read each other's series. A
selector without one (or with only `exported_namespace`) is read by `{slo="<name>"}` alone, as
before."""

import importlib.util
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gen_slo_rules", ROOT / "scripts/gen_slo_rules.py")
assert spec
assert spec.loader
gen: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

_check_spec = importlib.util.spec_from_file_location("check_apps", ROOT / "scripts/check-apps.py")
assert _check_spec
assert _check_spec.loader
check_apps: Any = importlib.util.module_from_spec(_check_spec)
_check_spec.loader.exec_module(check_apps)


def _alerts(**extra: Any) -> dict[str, str]:
    slo_spec = {
        "window": "30d",
        "runbook_url": "https://example.test/RUNBOOK.md#slo",
        **extra,
        "slos": [
            {
                "name": "ack-latency",
                "description": "POST /ack answers in under 0.5 s",
                "objective": 0.99,
                "sli": {"type": "latency", "selector": 'route="/ack"', "threshold_seconds": 0.5},
            }
        ],
    }
    rules = [r for g in gen.build(slo_spec)["groups"] for r in g["rules"]]
    return {r["labels"]["severity"]: r["expr"] for r in rules if "alert" in r}


def test_with_the_key_a_ticket_needs_enough_requests_in_each_long_window() -> None:
    alerts = _alerts(min_ticket_events=1000)
    for long in ("1d", "3d"):
        assert f'slo:sli_events:increase{long}{{slo="ack-latency"}} >= 1000' in alerts["ticket"]
    assert f">= {gen.MIN_BAD_EVENTS}" in alerts["page"]
    assert ">= 1000" not in alerts["page"]


def test_without_the_key_the_rules_are_as_before() -> None:
    """The key only adds the request clauses: take them out and the rest is identical."""
    keyed = _alerts(min_ticket_events=1000)
    for long in ("1d", "3d"):
        clause = f' and slo:sli_events:increase{long}{{slo="ack-latency"}} >= 1000'
        keyed = {severity: expr.replace(clause, "") for severity, expr in keyed.items()}
    assert _alerts() == keyed


def _rules(selector: str) -> list[dict[str, Any]]:
    """One latency and one availability SLO on `selector`, with `min_ticket_events` set."""
    slos: list[dict[str, Any]] = [
        {
            "name": "ack-latency",
            "description": "POST /ack answers in under 0.5 s",
            "objective": 0.99,
            "sli": {"type": "latency", "selector": selector, "threshold_seconds": 0.5},
        },
        {
            "name": "ack-availability",
            "description": "POST /ack does not fail",
            "objective": 0.99,
            "sli": {"type": "availability", "selector": selector},
        },
    ]
    slo_spec = {
        "window": "30d",
        "runbook_url": "https://example.test/RUNBOOK.md#slo",
        "min_ticket_events": 1000,
        "slos": slos,
    }
    return [r for g in gen.build(slo_spec)["groups"] for r in g["rules"]]


def _slo_reads(rules: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """(rule name, matchers) of each recorded `slo:*` series the alerts and the budget read."""
    reads: list[tuple[str, str]] = []
    for r in rules:
        if "alert" in r or r["record"] == "slo:error_budget_remaining:ratio":
            for matchers in re.findall(r"slo:[a-z_:0-9]+(\{[^}]*\})", r["expr"]):
                reads.append((r["labels"]["slo"], matchers))
    return reads


def test_two_apps_with_the_same_slo_names_each_read_only_their_own_namespaces() -> None:
    for app, other in (("alpha", "beta"), ("beta", "alpha")):
        own = {f"{app}-staging", f"{app}-prod"}
        others = {f"{other}-staging", f"{other}-prod"}
        rules = _rules(f'namespace=~"{app}-.*", route="/ack"')
        assert any("alert" in r for r in rules)
        for r in rules:
            assert check_apps.unscoped_selectors(r["expr"], app, own, others) == [], r


def test_the_namespace_matcher_is_copied_verbatim_after_the_slo_label() -> None:
    for matcher in ('namespace=~"alpha-.*"', 'namespace="alpha-prod"'):
        reads = _slo_reads(_rules(f'{matcher}, route="/ack"'))
        assert reads
        assert set(reads) == {
            (slo, f'{{slo="{slo}", {matcher}}}') for slo in ("ack-latency", "ack-availability")
        }


def test_a_selector_without_a_namespace_matcher_reads_by_slo_name_alone() -> None:
    for selector in ('route="/ack"', 'exported_namespace="x", route="/ack"'):
        reads = _slo_reads(_rules(selector))
        slos = ("ack-latency", "ack-availability")
        assert set(reads) == {(slo, f'{{slo="{slo}"}}') for slo in slos}


def test_an_exported_namespace_selector_adds_nothing_to_the_alerts_or_the_budget() -> None:
    plain = _rules('route="/ack"')
    exported = _rules('exported_namespace="x", route="/ack"')
    for p, e in zip(plain, exported, strict=True):
        if "alert" in p or p["record"] == "slo:error_budget_remaining:ratio":
            assert p["expr"] == e["expr"]
