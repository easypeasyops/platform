"""The priority classes (PT-380; docs/DESIGN.md, Priority classes)."""

from pathlib import Path

import yaml

from tests.test_platform import _render

ROOT = Path(__file__).resolve().parent.parent
FILE = "deploy/platform/priority-classes/priority-classes.yaml"
CLASSES = {c["metadata"]["name"]: c for c in yaml.safe_load_all((ROOT / FILE).read_text())}


def test_prod_outranks_a_pod_without_a_class_which_outranks_staging() -> None:
    """0 is a pod without a class: an app's staging, which moves to a new chart first, must not
    outrank its prod until that moves too. Under -10 a cluster autoscaler ignores the pod."""
    value = {name: c["value"] for name, c in CLASSES.items()}
    assert set(value) == {"platform", "prod", "staging", "batch"}
    assert -10 <= value["batch"] < value["staging"] < 0 < value["prod"] < value["platform"]
    assert not any(c.get("globalDefault") for c in CLASSES.values())


def test_the_classes_exist_before_argo_cd_and_are_never_pruned() -> None:
    """The API server refuses a pod whose class doesn't exist, and Argo CD's pods come first."""
    script = (ROOT / "scripts/cluster.sh").read_text()
    install = script[script.index("\ninstall() {") : script.index("\nplatform() {")]
    assert install.index(FILE) < install.index("\n  install_argocd\n")
    (app,) = [a for a in _render() if a["metadata"]["name"] == "priority-classes"]
    assert app["spec"]["source"]["path"] == str(Path(FILE).parent)
    for name, c in CLASSES.items():
        options = c["metadata"]["annotations"]["argocd.argoproj.io/sync-options"]
        assert options == "Prune=false", name
