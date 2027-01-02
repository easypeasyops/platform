"""The "Why an SLO alert fires" dashboard (PT-430): it draws the windows, the limits and the
counts that scripts/gen_slo_rules.py alerts on, so a change there must change it too."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_alerting import PROMETHEUS_IMAGE, _docker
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


def _last_over(severity: str) -> tuple[str, int]:
    """When the last 5 minutes were last over the severity's lowest limit, looking back over its
    longest short window; and that window in seconds. After that long within the limit no
    short window can be over it, so the alert has cleared."""
    (pairs,) = [p for s, p, _ in gen.BURN_ALERTS if s == severity]
    seconds = {short: int(short[:-1]) * {"m": 60, "h": 3600}[short[-1]] for _, short, _ in pairs}
    window = max(seconds, key=lambda w: seconds[w])
    over = (
        f"slo:sli_error:ratio_rate5m{SELECTOR} > on (slo) group_left () "
        f"({_limit(min(rate for _, _, rate in pairs))})"
    )
    return f"max(max_over_time(timestamp({over})[{window}:1m]))", seconds[window]


def test_it_says_what_to_do_and_when_the_alert_clears_at_the_latest() -> None:
    recent = {"page": 600, "ticket": 3600}
    todo, clears = _exprs("What to do"), _exprs("Clears at the latest")
    for i, (severity, _, _) in enumerate(gen.BURN_ALERTS):
        last, window = _last_over(severity)
        assert f"(time() - {last} < bool {recent[severity]} or vector(0))" in todo[i]
        assert f"1000 * ({last} + {window})" in clears[i]


@pytest.mark.integration
def test_each_verdict_on_made_up_series(tmp_path: Path) -> None:
    """Half of all requests are bad for 10 minutes, then none. The ticket fires from 5m to
    100m and the page from 5m to 25m."""
    _docker()
    of = 'namespace="a-prod",slo="x"'
    alert = f'ALERTS{{alertname="XBudgetBurn",alertstate="firing",{of},severity='
    series = {
        'slo:objective:ratio{slo="x"}': "0.99x130",
        f"slo:sli_error:ratio_rate5m{{{of}}}": "0.5x10 0x119",
        f"slo:sli_events:increase1h{{{of}}}": "100x130",
        f'{alert}"ticket"}}': "_x5 1x95",
        f'{alert}"page"}}': "_x5 1x20",
    }

    def at(minute: int, severity: str, verdict: int, clears: int | None) -> list[dict[str, Any]]:
        tests = []
        for title, value in (("What to do", verdict), ("Clears at the latest", clears)):
            for (shown, _, _), expr in zip(gen.BURN_ALERTS, _exprs(title), strict=True):
                for name, of in (("namespace", "a-prod"), ("slo", "x"), ("severity", severity)):
                    expr = expr.replace(f"${name}", of)
                samples = [{"labels": f'{{severity="{severity}"}}', "value": value}]
                mine = shown == severity and value is not None
                tests.append(
                    {
                        "expr": expr,
                        "eval_time": f"{minute}m",
                        "exp_samples": samples if mine else [],
                    }
                )
        return tests

    minute = 60_000  # ms, as Grafana reads a time
    scenario = {
        "evaluation_interval": "1m",
        "tests": [
            {
                "interval": "1m",
                "input_series": [{"series": s, "values": v} for s, v in series.items()],
                "promql_expr_test": [
                    *at(3, "ticket", 0, None),  # not firing yet
                    *at(10, "ticket", 2, (10 + 360) * minute),  # still happening
                    *at(60, "ticket", 2, (10 + 360) * minute),  # 50 minutes since: too soon
                    *at(75, "ticket", 1, (10 + 360) * minute),  # recovering
                    *at(110, "ticket", 0, None),  # cleared
                    *at(15, "page", 2, (10 + 30) * minute),
                    *at(21, "page", 1, (10 + 30) * minute),
                ],
            }
        ],
    }
    (tmp_path / "verdict_test.yaml").write_text(yaml.safe_dump(scenario, sort_keys=False))
    tmp_path.chmod(0o755)  # the promtool container runs as nobody
    (tmp_path / "verdict_test.yaml").chmod(0o644)
    result = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{tmp_path}:/t:ro", "--entrypoint", "promtool",
         PROMETHEUS_IMAGE, "test", "rules", "/t/verdict_test.yaml"],
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


def test_an_idle_app_s_alert_reads_not_firing() -> None:
    """Without requests an error ratio is NaN; a count of requests is 0."""
    count = f" or 0 * max(slo:sli_events:increase1h{SELECTOR})"
    (expr,) = _exprs("The alert")
    assert expr.endswith(count)
    assert all(count in expr for expr in _exprs("What to do"))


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
