"""scripts/gen_slo_rules.py's burn-rate alerts: with `min_ticket_events` in the spec, a ticket
needs that many requests in its long window and a page doesn't (a real incident on a quiet
service still pages); without it, no alert counts requests."""

import importlib.util
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gen_slo_rules", ROOT / "scripts/gen_slo_rules.py")
assert spec
assert spec.loader
gen: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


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
