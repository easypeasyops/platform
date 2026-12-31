"""The service chart's priority class (PT-380): every pod an app's release makes names the class
of its environment (`environment`), or none where the platform has no class for it."""

import re
from pathlib import Path

import pytest
import yaml

from tests.test_priority_classes import CLASSES, _classes
from tests.test_service_job_pods import BASE, CHART, _render

TEMPLATES = CHART / "templates"


def _golden(app: str, env: str) -> dict[str, str | None]:
    text = (CHART / "tests" / app / f"{env}.golden.yaml").read_text()
    return _classes([d for d in yaml.safe_load_all(text) if d])


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("prod", "prod"), ("staging", "staging"), ("ops", "staging"), ("", None), ("qa", None)],
)
def test_the_class_follows_the_environment(
    tmp_path: Path, environment: str, expected: str | None
) -> None:
    found = _classes(_render(tmp_path, BASE | {"environment": environment}))
    assert set(found.values()) == {expected}
    assert expected is None or expected in CLASSES


def test_every_pod_in_the_goldens_has_its_environment_s_class() -> None:
    """The goldens between them render every kind of pod the chart has."""
    kinds = set()
    for golden in sorted((CHART / "tests").glob("*/*.golden.yaml")):
        values = yaml.safe_load(
            golden.with_name(golden.name.replace(".golden", "-values")).read_text()
        )
        environment = values.get("environment", "")
        expected = {"prod": "prod", "staging": "staging", "ops": "staging"}.get(environment)
        found = _golden(golden.parent.name, golden.name.removesuffix(".golden.yaml"))
        assert {p: c for p, c in found.items() if c != expected} == {}, golden
        kinds |= {pod.split("/")[0] for pod in found}
    assert {"AnalysisTemplate", "Cluster", "CronJob", "Deployment", "Job", "Rollout",
            "StatefulSet"} <= kinds  # fmt: skip


def test_no_template_makes_a_pod_without_the_helper() -> None:
    """A new pod template can't forget it: one include for each pod spec."""
    for f in sorted(TEMPLATES.glob("*")):
        text = f.read_text()
        pods = len(re.findall(r"(?m)^ *(?:containers:|instances: )", text))
        assert text.count('include "service.priorityClass"') == pods, f.name
