"""scripts/sbom-diff.py (PT-261): what changed between two releases' bills of materials, as
Markdown for a PR comment. Fixtures are the shape `docker buildx
imagetools inspect --format '{{ json .SBOM }}'` prints: SPDX 2.3, one document per platform.
"""

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sbom_diff", ROOT / "scripts/sbom-diff.py")
assert _spec
assert _spec.loader
sd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sd)


def _pkg(name: str, version: str | None, purl: str | None) -> dict[str, Any]:
    refs = [{"referenceType": "purl", "referenceLocator": purl}] if purl else []
    return {"name": name, "versionInfo": version, "externalRefs": refs}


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
