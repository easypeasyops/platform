"""The adopter run (PT-297, .github/workflows/adopter-e2e.yml) answers github.com itself, so
nothing it installs may download from there (PT-429)."""

import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
VALUES = "deploy/argocd/platform/values.yaml"


def test_no_component_it_installs_has_a_chart_outside_an_oci_registry(tmp_path: Path) -> None:
    """A chart in an HTTP repository may be a download from github.com (Headlamp's is), which
    the run's stand-in can't serve: the made-up org's tree turns its component off."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/adopter-e2e.yml").read_text())
    names = [step.get("name", "") for step in workflow["jobs"]["adopt"]["steps"]]
    off = [n for n in names if n.startswith("No component whose chart")]
    assert len(off) == 1, "the step that turns such components off"
    step = workflow["jobs"]["adopt"]["steps"][names.index(off[0])]
    served = names.index("The made-up org's repo, served as GitHub would")
    assert names.index(off[0]) < served, "off before the tree is committed"

    values = tmp_path / VALUES
    values.parent.mkdir(parents=True)
    values.write_text((ROOT / VALUES).read_text())
    subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], cwd=tmp_path, check=True)
    after = yaml.safe_load(values.read_text())
    http = {name for name, chart in after["charts"].items() if chart["repo"].startswith("https://")}
    assert "headlamp" in http
    # Never on kind: only where the create step hands over cluster.load_balancer_controller.
    http.discard("awsLoadBalancerController")
    # Any other must be off by its own component: one without (or gated by another) fails here.
    assert [n for n in sorted(http) if after["components"].get(n) is not False] == []
