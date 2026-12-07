"""Every cloud's create step outputs the same names (PT-155; DESIGN, Cluster contract, "What
create hands to install"): `cluster.sh install` hands them to the root as `cluster.<output>`
without reading them, so a name one module adds or drops is a key the root gets on one cloud
only. Each module's own tests check its values; this checks only that the names agree, in
the modules and in the roots a run applies."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODULES = {"gke": ROOT / "infra/gcp/modules/gke", "eks": ROOT / "infra/aws/modules/eks"}
ROOTS = {"gke": ROOT / "infra/gcp/gke", "eks": ROOT / "infra/aws/eks"}
OUTPUT = re.compile(r'^output\s+"([^"]+)"', re.MULTILINE)


def outputs(directory: Path) -> set[str]:
    return {name for tf in directory.glob("*.tf") for name in OUTPUT.findall(tf.read_text())}


def test_modules_output_the_same_names() -> None:
    gke, eks = outputs(MODULES["gke"]), outputs(MODULES["eks"])
    assert gke, "modules/gke declares no outputs: the pattern no longer finds them"
    assert gke == eks, f"only gke: {sorted(gke - eks)}; only eks: {sorted(eks - gke)}"


@pytest.mark.parametrize("cloud", sorted(ROOTS))
def test_root_outputs_its_modules_names(cloud: str) -> None:
    assert outputs(ROOTS[cloud]) == outputs(MODULES[cloud])
