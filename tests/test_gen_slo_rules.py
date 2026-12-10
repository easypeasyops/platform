"""scripts/gen_slo_rules.py's burn-rate alerts: a ticket needs MIN_TICKET_EVENTS requests in
its long window, a page doesn't (a real incident on a quiet service still pages)."""

import importlib.util
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("gen_slo_rules", ROOT / "scripts/gen_slo_rules.py")
assert spec
assert spec.loader
gen: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

SPEC = {
    "window": "30d",
    "runbook_url": "https://example.test/RUNBOOK.md#slo",
    "slos": [
        {
            "name": "ack-latency",
            "description": "POST /ack answers in under 0.5 s",
            "objective": 0.99,
            "sli": {"type": "latency", "selector": 'route="/ack"', "threshold_seconds": 0.5},
        }
    ],
}


def _alerts() -> dict[str, str]:
    rules = [r for g in gen.build(SPEC)["groups"] for r in g["rules"]]
    return {r["labels"]["severity"]: r["expr"] for r in rules if "alert" in r}


def test_a_ticket_needs_enough_requests_in_each_long_window() -> None:
    ticket = _alerts()["ticket"]
    for long in ("1d", "3d"):
        assert (
            f'slo:sli_events:increase{long}{{slo="ack-latency"}} >= {gen.MIN_TICKET_EVENTS}'
            in ticket
        )


def test_a_page_needs_only_its_bad_events() -> None:
    page = _alerts()["page"]
    assert f">= {gen.MIN_BAD_EVENTS}" in page
    assert f">= {gen.MIN_TICKET_EVENTS}" not in page
