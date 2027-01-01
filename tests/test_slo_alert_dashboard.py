"""The "Why an SLO alert fires" dashboard (PT-430): it draws the windows, the limits and the
counts that scripts/gen_slo_rules.py alerts on, so a change there must change it too."""

import json
import re
from typing import Any

from tests.test_front_door import CHART
from tests.test_gen_slo_rules import gen

DASHBOARD = json.loads((CHART / "files/slo-alert-dashboard.json").read_text())
SELECTOR = '{namespace="$namespace", slo="$slo"}'


def _exprs(title: str) -> list[str]:
    (panel,) = [p for p in DASHBOARD["panels"] if p["title"].startswith(title)]
    return [t["expr"] for t in panel["targets"]]


def _for(severity: str, expr: str) -> str:
    """`expr`, when the dashboard shows this severity; else nothing."""
    return (
        f'label_replace({expr}, "severity", "{severity}", "", "") and on (severity) '
        'label_replace(vector(1), "severity", "$severity", "", "")'
    )


def _limit(rate: float) -> str:
    return f'{rate:g} * (1 - slo:objective:ratio{{slo="$slo"}})'


def test_it_opens_on_the_alert_a_link_names() -> None:
    assert DASHBOARD["uid"] == "slo-alert"
    variables = {v["name"]: v for v in DASHBOARD["templating"]["list"]}
    assert set(variables) == {"datasource", "namespace", "slo", "severity"}
    severities = [o["value"] for o in variables["severity"]["options"]]
    assert severities == [severity for severity, _, _ in gen.BURN_ALERTS]


def test_each_pair_of_windows_is_drawn_against_its_limit() -> None:
    for i, title in enumerate(["First way to fire", "Second way to fire"]):
        want = []
        for severity, pairs, _ in gen.BURN_ALERTS:
            assert len(pairs) == 2, "a panel for each pair"
            long, short, rate = pairs[i]
            want += [
                _for(severity, f"slo:sli_error:ratio_rate{long}{SELECTOR}"),
                _for(severity, f"slo:sli_error:ratio_rate{short}{SELECTOR}"),
                _for(severity, _limit(rate)),
            ]
        assert _exprs(title) == want


def test_each_window_is_shown_as_a_share_of_its_limit() -> None:
    assert _exprs("Now, as a share of the limit") == [
        _for(
            severity,
            f"slo:sli_error:ratio_rate{w}{SELECTOR} / on (slo) group_left () ({_limit(rate)})",
        )
        for severity, pairs, _ in gen.BURN_ALERTS
        for long, short, rate in pairs
        for w in (long, short)
    ]


def test_the_long_windows_requests_are_counted() -> None:
    want = []
    for severity, pairs, _ in gen.BURN_ALERTS:
        for long, _, _ in pairs:
            total = f"slo:sli_events:increase{long}{SELECTOR}"
            bad = f"slo:sli_error:ratio_rate{long}{SELECTOR} * {total}"
            want += [_for(severity, bad), _for(severity, total)]
    assert _exprs("Requests") == want
    (text,) = [p for p in DASHBOARD["panels"] if p["type"] == "text"]
    assert f"at least {gen.MIN_BAD_EVENTS} bad requests" in text["options"]["content"]
    for severity, _, hold in gen.BURN_ALERTS:
        assert re.search(
            rf"{hold.removesuffix('m')} minutes \({severity}\)", text["options"]["content"]
        )


def test_an_idle_app_s_alert_reads_not_firing() -> None:
    """Without requests an error ratio is NaN; a count of requests is 0."""
    (expr,) = _exprs("The alert")
    assert expr.endswith(f" or 0 * max(slo:sli_events:increase1h{SELECTOR})")


def test_it_reads_only_series_the_generator_records() -> None:
    spec: dict[str, Any] = {
        "window": "30d",
        "runbook_url": "https://example.test",
        "slos": [
            {
                "name": "x",
                "description": "x",
                "objective": 0.99,
                "sli": {"type": "availability", "selector": 'namespace="x"'},
            }
        ],
    }
    (group,) = gen.build(spec)["groups"]
    recorded = {r["record"] for r in group["rules"] if "record" in r}
    used = set(re.findall(r"slo:\w+:\w+", json.dumps(DASHBOARD)))
    assert used
    assert used <= recorded
