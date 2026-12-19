"""scripts/sbom-diff.py (PT-261): what changed between two releases' bills of materials, as
Markdown for a PR comment. Fixtures are the shape `docker buildx
imagetools inspect --format '{{ json .SBOM }}'` prints: SPDX 2.3, one document per platform
(or, for a single-platform image, the one document unkeyed).
"""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sbom_diff", ROOT / "scripts/sbom-diff.py")
assert _spec
assert _spec.loader
sd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sd)


def _pkg(
    name: str, version: str | None, purl: str | None, licence: str | None = None
) -> dict[str, Any]:
    refs = [{"referenceType": "purl", "referenceLocator": purl}] if purl else []
    found = {"name": name, "versionInfo": version, "externalRefs": refs}
    return {**found, "licenseDeclared": licence} if licence else found


def _sbom(*packages: dict[str, Any], platform: str = "linux/arm64") -> dict[str, Any]:
    return {platform: {"SPDX": {"spdxVersion": "SPDX-2.3", "packages": list(packages)}}}


OLD = _sbom(
    _pkg("adduser", "3.152", "pkg:deb/debian/adduser@3.152?arch=all&distro=debian-13.8"),
    _pkg("protobuf", "6.31.1", "pkg:pypi/protobuf@6.31.1"),
    _pkg("requests", "2.32.3", "pkg:pypi/requests@2.32.3"),
    _pkg("login", "1:4.16.0-2", "pkg:deb/debian/login@1%3A4.16.0-2?arch=amd64"),
    _pkg("six", "1.16.0", "pkg:pypi/six@1.16.0"),
    # Same name, another ecosystem: a different package.
    _pkg("six", "1.16.0-7", "pkg:deb/debian/python3-six@1.16.0-7?arch=all"),
    _pkg("sbom", None, None),  # the document's own entry: no version, no purl
)
NEW = _sbom(
    _pkg("adduser", "3.152", "pkg:deb/debian/adduser@3.152?arch=all&distro=debian-13.9"),
    _pkg("protobuf", "7.36.2", "pkg:pypi/protobuf@7.36.2"),
    _pkg("requests", "2.32.5", "pkg:pypi/requests@2.32.5"),
    _pkg("login", "1:5.0.0-1", "pkg:deb/debian/login@1%3A5.0.0-1?arch=amd64"),
    _pkg("six", "1.16.0-7", "pkg:deb/debian/python3-six@1.16.0-7?arch=all"),
    _pkg("urllib3", "2.5.0", "pkg:pypi/urllib3@2.5.0"),
    _pkg("sbom", None, None),
)


def test_added_removed_and_major_bumped_packages_are_listed() -> None:
    change = sd.diff(sd.packages(OLD), sd.packages(NEW))
    assert change.added == [("pypi/urllib3", "2.5.0")]
    assert change.removed == [("pypi/six", "1.16.0")]
    # A major bump is the first number of the version, after any epoch (`1:`).
    assert change.major == [
        ("deb/debian/login", "1:4.16.0-2", "1:5.0.0-1"),
        ("pypi/protobuf", "6.31.1", "7.36.2"),
    ]
    assert change.other == [("pypi/requests", "2.32.3", "2.32.5")]


def test_a_qualifier_alone_changing_is_no_change() -> None:
    """adduser's distro qualifier moved (debian-13.8 to 13.9); its version didn't."""
    change = sd.diff(sd.packages(OLD), sd.packages(NEW))
    assert "deb/debian/adduser" not in {c[0] for c in change.major + change.other}


def test_the_comment_has_its_marker_counts_and_sections() -> None:
    text = sd.comment(sd.diff(sd.packages(OLD), sd.packages(NEW)), "sha256:aaa", "sha256:bbb")
    assert text.startswith(sd.MARKER + "\n")
    assert "`sha256:aaa` → `sha256:bbb`" in text
    assert "**1 added, 1 removed, 2 major bumps**, 1 other version change." in text
    assert "| `pypi/urllib3` | 2.5.0 |" in text
    assert "| `pypi/protobuf` | 6.31.1 | 7.36.2 |" in text
    assert "requests" not in text  # other changes are counted, not listed


def test_a_name_listed_twice_keeps_both_versions() -> None:
    """pip from the base image and again from the venv: neither hides the other."""
    twice = _sbom(
        _pkg("pip", "25.1", "pkg:pypi/pip@25.1"),
        _pkg("pip", "24.0", "pkg:pypi/pip@24.0"),
    )
    once = _sbom(_pkg("pip", "25.1", "pkg:pypi/pip@25.1"))
    assert sd.packages(twice) == {"pypi/pip": "24.0, 25.1"}
    assert sd.diff(sd.packages(once), sd.packages(twice)).major == [
        ("pypi/pip", "25.1", "24.0, 25.1")
    ]


def test_a_percent_encoded_name_is_decoded() -> None:
    document = _sbom(_pkg("@types/node", "20.1.0", "pkg:npm/%40types/node@20.1.0"))
    assert sd.packages(document) == {"npm/@types/node": "20.1.0"}


def test_no_change_says_so() -> None:
    text = sd.comment(sd.diff(sd.packages(OLD), sd.packages(OLD)), "sha256:a", "sha256:a")
    assert "No package added, removed or changed." in text


def test_a_platform_the_document_lacks_is_an_error() -> None:
    with pytest.raises(SystemExit, match="linux/s390x"):
        sd.packages(OLD, "linux/s390x")


def test_a_single_platform_image_is_read_without_a_platform_key() -> None:
    # A single-platform image's .SBOM is the one SPDX document, not keyed by platform (PT-317).
    single = {"SPDX": OLD["linux/arm64"]["SPDX"]}
    assert sd.packages(single) == sd.packages(OLD)
    assert sd.licences(single) == sd.licences(OLD)
    assert sd.trivy_input(single) == sd.trivy_input(OLD)


@pytest.mark.parametrize("document", [None, {}])
def test_an_image_without_a_bill_of_materials_is_an_error(document: Any) -> None:
    with pytest.raises(SystemExit, match="no bill of materials"):
        sd.packages(document)
    with pytest.raises(SystemExit, match="no bill of materials"):
        sd.trivy_input(document)


def test_the_command_line_fails_on_an_image_without_a_bill_of_materials(tmp_path: Path) -> None:
    # `{{ json .SBOM }}` prints null for an image built without `sbom: true`: the script
    # exits non-zero, which the reusable workflow reports as "could not read or scan".
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    old.write_text(json.dumps(OLD))
    new.write_text("null")
    run = subprocess.run(
        [sys.executable, ROOT / "scripts/sbom-diff.py", old, new,
         "--old-digest", "sha256:aaa", "--new-digest", "sha256:bbb"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode != 0
    assert "no bill of materials" in run.stderr


def test_the_command_line_writes_the_comment(tmp_path: Path) -> None:
    old, new, out = tmp_path / "old.json", tmp_path / "new.json", tmp_path / "comment.md"
    old.write_text(json.dumps(OLD))
    new.write_text(json.dumps(NEW))
    run = subprocess.run(
        [sys.executable, ROOT / "scripts/sbom-diff.py", old, new,
         "--old-digest", "sha256:aaa", "--new-digest", "sha256:bbb", "--out", out],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    assert out.read_text().startswith(sd.MARKER)


def test_the_reusable_workflow_finds_the_comment_by_the_scripts_marker() -> None:
    """reusable-sbom-diff.yml matches its own comment by MARKER's fixed start: the two stay
    in step, or every push would add a comment."""
    workflow = (ROOT / ".github/workflows/reusable-sbom-diff.yml").read_text()
    match = re.search(r'startswith\("([^"]+)"\)', workflow)
    assert match
    assert sd.MARKER.startswith(match.group(1))
    assert ".platform/scripts/sbom-diff.py" in workflow


ALLOWED = ["MIT", "Apache-2.0", "BSD-2-Clause"]
POLICY: dict[str, Any] = {"licences": {"allowed": ALLOWED}, "exceptions": []}
BASE = _sbom(_pkg("requests", "2.32.3", "pkg:pypi/requests@2.32.3", "Apache-2.0"))
BASE_PACKAGES = BASE["linux/arm64"]["SPDX"]["packages"]
PYYAML = _pkg("pyyaml", "5.3", "pkg:pypi/pyyaml@5.3", "MIT")
PYYAML_CVE = {
    "VulnerabilityID": "CVE-2020-14343",
    "PkgName": "pyyaml",
    "PkgIdentifier": {"PURL": "pkg:pypi/pyyaml@5.3"},
    "InstalledVersion": "5.3",
    "FixedVersion": "5.4",
    "Severity": "CRITICAL",
}
PYYAML_LINE = "pypi/pyyaml 5.3: CVE-2020-14343 is critical, fixed in 5.4"


def _trivy(*vulns: dict[str, Any]) -> dict[str, Any]:
    return {"Results": [{"Vulnerabilities": list(vulns)}]}


def _findings(new: dict[str, Any], vulns: dict[str, Any], policy: dict[str, Any] = POLICY) -> Any:
    change = sd.diff(sd.packages(BASE), sd.packages(new))
    return sd.findings(change, sd.licences(new), vulns, policy)


def test_licences_skip_os_packages_and_unasserted_values() -> None:
    document = _sbom(
        _pkg("a", "1", "pkg:pypi/a@1", "MIT"),
        _pkg("b", "1", "pkg:deb/debian/b@1?arch=all", "GPL-3.0-only"),
        _pkg("c", "1", "pkg:pypi/c@1", "NOASSERTION"),
        _pkg("d", "1", "pkg:pypi/d@1", "NONE"),
        _pkg("e", "1", "pkg:pypi/e@1"),
    )
    assert sd.licences(document) == {"pypi/a": {"MIT"}}


@pytest.mark.parametrize(
    ("expression", "ok"),
    [
        ("MIT", True),
        ("mit", True),
        ("GPL-3.0-only", False),
        ("(Apache-2.0 AND BSD-2-Clause)", True),
        ("GPL-3.0-only OR MIT", True),
        ("MIT AND GPL-3.0-only", False),
        ("GPL-3.0-only OR MIT AND Apache-2.0", True),
        ("Apache-2.0 WITH LLVM-exception", True),
        ("LicenseRef-Foo", False),
        ("MIT AND", False),
        ("(MIT", False),
    ],
)
def test_a_licence_expression_is_judged_by_its_operators(expression: str, ok: bool) -> None:
    assert sd.licence_allowed(expression, set(ALLOWED)) is ok


def test_a_clean_diff_has_no_findings() -> None:
    assert _findings(_sbom(*BASE_PACKAGES, PYYAML), _trivy()) == []


def test_a_critical_cve_with_a_fix_on_an_added_package_is_a_finding() -> None:
    assert _findings(_sbom(*BASE_PACKAGES, PYYAML), _trivy(PYYAML_CVE)) == [PYYAML_LINE]


def test_a_high_or_unfixed_cve_is_not_a_finding() -> None:
    new = _sbom(*BASE_PACKAGES, PYYAML)
    high = {**PYYAML_CVE, "Severity": "HIGH"}
    unfixed = {**PYYAML_CVE, "FixedVersion": ""}
    assert _findings(new, _trivy(high, unfixed)) == []
    assert _findings(new, {"Results": None}) == []


def test_a_disallowed_licence_on_an_added_package_is_a_finding() -> None:
    gpl = _pkg("gplthing", "1.0", "pkg:pypi/gplthing@1.0", "GPL-3.0-only")
    assert _findings(_sbom(*BASE_PACKAGES, gpl), _trivy()) == [
        "pypi/gplthing: licence GPL-3.0-only is not on the allowlist"
    ]


def test_an_exception_drops_only_its_own_finding() -> None:
    new = _sbom(*BASE_PACKAGES, PYYAML)
    other = {**PYYAML_CVE, "VulnerabilityID": "CVE-2099-1"}
    excuse = {"package": "pypi/pyyaml", "cve": "CVE-2020-14343", "reason": "not reachable"}
    assert _findings(new, _trivy(PYYAML_CVE, other), {**POLICY, "exceptions": [excuse]}) == [
        "pypi/pyyaml 5.3: CVE-2099-1 is critical, fixed in 5.4"
    ]
    gpl = _pkg("gplthing", "1.0", "pkg:pypi/gplthing@1.0", "GPL-3.0-only")
    excuse = {"package": "pypi/gplthing", "licence": "GPL-3.0-only", "reason": "dev tool"}
    assert _findings(_sbom(*BASE_PACKAGES, gpl), _trivy(), {**POLICY, "exceptions": [excuse]}) == []


def test_a_removed_package_with_a_critical_cve_is_not_a_finding() -> None:
    old = _sbom(*BASE_PACKAGES, PYYAML)
    change = sd.diff(sd.packages(old), sd.packages(BASE))
    assert sd.findings(change, sd.licences(old), _trivy(PYYAML_CVE), POLICY) == []


def test_an_os_package_licence_is_never_checked() -> None:
    deb = _pkg("bash", "5.2", "pkg:deb/debian/bash@5.2?arch=arm64", "GPL-3.0-only")
    assert _findings(_sbom(*BASE_PACKAGES, deb), _trivy()) == []


def test_the_comment_reports_findings_and_whether_they_fail_the_job() -> None:
    change = sd.diff(sd.packages(BASE), sd.packages(BASE))
    clean = sd.comment(change, "a", "b", findings=[])
    assert "No critical CVE with a fix and no licence outside the allowlist" in clean
    report = sd.comment(change, "a", "b", findings=[PYYAML_LINE])
    assert PYYAML_LINE in report
    assert "report only" in report
    assert "fails this job" in sd.comment(change, "a", "b", [PYYAML_LINE], fail_on="findings")


def test_the_command_line_writes_findings_and_exits_zero(tmp_path: Path) -> None:
    new = _sbom(*BASE_PACKAGES, PYYAML)
    files = {"old": BASE, "new": new, "trivy": _trivy(PYYAML_CVE), "policy": POLICY}
    for name, content in files.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(content))
    out, found = tmp_path / "comment.md", tmp_path / "findings.txt"
    run = subprocess.run(
        [sys.executable, ROOT / "scripts/sbom-diff.py",
         tmp_path / "old.json", tmp_path / "new.json",
         "--old-digest", "d", "--new-digest", "d", "--vulns", tmp_path / "trivy.json",
         "--policy", tmp_path / "policy.json", "--findings-out", found,
         "--fail-on", "findings", "--out", out],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    assert found.read_text().splitlines() == [PYYAML_LINE]
    assert PYYAML_LINE in out.read_text()


def test_the_policy_file_is_well_formed() -> None:
    policy = yaml.safe_load((ROOT / "scripts/sbom-policy.yaml").read_text())
    assert {"MIT", "Apache-2.0", "BSD-3-Clause"} <= set(policy["licences"]["allowed"])
    for exception in policy["exceptions"] or []:
        assert exception["package"]
        assert exception["reason"].strip()
        assert ("cve" in exception) != ("licence" in exception)


def test_trivy_input_names_the_distro_and_drops_a_stray_os_package() -> None:
    document = _sbom(
        _pkg("bash", "5.2", "pkg:deb/debian/bash@5.2?arch=arm64&distro=debian-13.8"),
        _pkg("libXau", "1.0.9", "pkg:rpm/almalinux/libXau@1.0.9-3.el8"),  # a wheel vendors it
        PYYAML,
        _pkg("sbom", None, None),
    )
    spdx, distro = sd.trivy_input(document)
    assert distro == "debian/13.8"
    assert [p["name"] for p in spdx["packages"]] == ["bash", "pyyaml", "sbom"]
