"""Cloud parity (PT-156; DESIGN, Profiles): the gke and eks profiles render the platform the
same, except where a cluster contract item says they differ.

Each cloud's render is the platform chart's, as `cluster.sh install` renders it with the
profile and the create step's outputs (fixtures in tests/cloud-parity/), with each chart
child's values files merged as Argo CD layers them (the charts themselves aren't pulled).
Every path where the two renders differ must be in deploy/profiles/differences.yaml, under
a contract item of DESIGN.md. A diff can't see a GKE-only value put into a file both clouds
share: it renders the same on both. So each cloud's markers (the values the list names for
it, and its provider domains) found anywhere in the other cloud's render fail too.
"""

import os
import re
import shutil
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_platform import FROM_PLATFORM_YAML
from tests.test_profiles import _merge

ROOT = Path(__file__).resolve().parent.parent
CLOUDS = ("gke", "eks")
DIFFERENCES = yaml.safe_load((ROOT / "deploy/profiles/differences.yaml").read_text())
DESIGN = (ROOT / "docs/DESIGN.md").read_text()


def _child_values(source: dict[str, Any]) -> None:
    """A chart child's values files, merged in order (a missing one ignored), then its
    valuesObject, in place of the file list: what its chart gets."""
    helm = source.get("helm", {})
    files = helm.pop("valueFiles", [])
    helm.pop("ignoreMissingValueFiles", None)
    if not files:
        return
    merged: Any = {}
    for name in files:
        path = ROOT / name.removeprefix("$values/")
        if path.is_file():
            merged = _merge(merged, yaml.safe_load(path.read_text()) or {})
    helm["values"] = _merge(merged, helm.pop("valuesObject", {}))


def _render(cloud: str) -> dict[str, Any]:
    if shutil.which("helm") is None:
        if os.environ.get("CI"):
            pytest.fail("helm is required in CI")
        pytest.skip("helm not installed")
    sets = (
        "arch=amd64",
        "revision=0123abc",
        "components.slack=false",
        "components.argocd=true",
        *FROM_PLATFORM_YAML,
    )
    out = subprocess.run(
        ["helm", "template", "platform", str(ROOT / "deploy/argocd/platform")]
        + [a for s in (*sets, "components.apps=true", f"profile={cloud}") for a in ("--set", s)]
        + ["-f", str(ROOT / "apps/front-door-probes.yaml")]
        + ["-f", str(ROOT / f"deploy/profiles/{cloud}/platform.yaml")]
        + ["-f", str(ROOT / f"tests/cloud-parity/{cloud}.yaml")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    docs = {}
    for doc in yaml.safe_load_all(out):
        if not doc:
            continue
        spec = doc.get("spec", {})
        for source in spec.get("sources", []) + ([spec["source"]] if "source" in spec else []):
            _child_values(source)
        docs[f"{doc['kind']}/{doc['metadata']['name']}"] = doc
    return docs


def _flat(value: Any, path: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        return {p: v for k, sub in value.items() for p, v in _flat(sub, f"{path}.{k}").items()}
    if isinstance(value, list) and value:
        return {p: v for i, sub in enumerate(value) for p, v in _flat(sub, f"{path}[{i}]").items()}
    return {path.lstrip("."): value}


@pytest.fixture(scope="module")
def renders() -> dict[str, dict[str, Any]]:
    return {cloud: _flat(_render(cloud)) for cloud in CLOUDS}


def _listed(path: str) -> bool:
    return any(fnmatchcase(path, p) for entry in DIFFERENCES["items"] for p in entry["paths"])


def _differing(renders: dict[str, Any]) -> list[str]:
    gke, eks = renders["gke"], renders["eks"]
    return sorted(
        p for p in gke.keys() | eks.keys() if gke.get(p, KeyError) != eks.get(p, KeyError)
    )


def test_the_clouds_differ_only_where_a_contract_item_says(renders: dict[str, Any]) -> None:
    gke, eks = renders["gke"], renders["eks"]
    unlisted = [
        f"{path}: gke {gke.get(path, '(absent)')!r}, eks {eks.get(path, '(absent)')!r}"
        for path in _differing(renders)
        if not _listed(path)
    ]
    assert not unlisted, "differ outside deploy/profiles/differences.yaml:\n" + "\n".join(unlisted)


def test_every_listed_difference_still_differs(renders: dict[str, Any]) -> None:
    differing = _differing(renders)
    listed = [p for e in DIFFERENCES["items"] for p in e["paths"]]
    stale = [p for p in listed if not any(fnmatchcase(d, p) for d in differing)]
    assert not stale, f"listed in deploy/profiles/differences.yaml, but the same on both: {stale}"


def test_every_listed_difference_names_a_contract_item_of_design_md() -> None:
    anchors = set(re.findall(r'<a id="(c-[a-z-]+)"></a>', DESIGN))
    assert {e["item"] for e in DIFFERENCES["items"]} <= anchors


def _markers(cloud: str) -> set[str]:
    return set(DIFFERENCES["markers"][cloud]) | {
        str(v) for e in DIFFERENCES["items"] for v in e.get(cloud, [])
    }


@pytest.mark.parametrize(("cloud", "other"), [("gke", "eks"), ("eks", "gke")])
def test_no_marker_of_one_cloud_in_the_other_s_render(
    renders: dict[str, Any], cloud: str, other: str
) -> None:
    leaks = [
        f"{path}: {value!r} has {other}'s {marker!r}"
        for path, value in sorted(renders[cloud].items())
        for marker in sorted(_markers(other))
        if isinstance(value, str) and marker in value
    ]
    assert not leaks, f"{other}'s values in {cloud}'s render (a shared file?):\n" + "\n".join(leaks)
