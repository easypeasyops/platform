#!/usr/bin/env python3
"""What changed between two releases' bills of materials, as Markdown for a PR comment (PT-261).

    scripts/sbom-diff.py <old.json> <new.json> --old-digest <d> --new-digest <d> \\
        [--platform linux/arm64] [--out <file>]

Each file is what `docker buildx imagetools inspect <image>@<digest> --format '{{ json .SBOM
}}'` prints for an app release built with BuildKit's `sbom: true` (links' release.yml): an
SPDX 2.3 document per platform. It reads linux/arm64, the laptop's kind node, by default.
A package is its purl without version or qualifiers (`pypi/protobuf`, `deb/debian/login`),
so the same name in two ecosystems stays two packages and a qualifier alone changing
(Debian's point release) is no change. A name listed more than once (pip in the base image
and in the venv) keeps all its versions. The comment lists packages added, removed and
major-bumped (the version's first number, after any epoch, went up or down) and counts the
other version changes. A report only: it fails nothing.
"""

import argparse
import json
import re
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MARKER = "<!-- sbom-diff (PT-261): this comment is replaced on each push -->"


def packages(document: dict[str, Any], platform: str = "linux/arm64") -> dict[str, str]:
    """{package: version} for one platform's SPDX document. Entries without a purl (the
    document's own) are left out."""
    if platform not in document:
        raise SystemExit(f"sbom-diff: no {platform} in the bill of materials: {sorted(document)}")
    found: dict[str, set[str]] = {}
    for package in document[platform]["SPDX"]["packages"]:
        purls = [
            ref["referenceLocator"]
            for ref in package.get("externalRefs", [])
            if ref.get("referenceType") == "purl"
        ]
        if not purls:
            continue
        # pkg:<type>/<namespace>/<name>@<version>?<qualifiers>
        name = urllib.parse.unquote(purls[0].removeprefix("pkg:").split("@")[0].split("?")[0])
        found.setdefault(name, set()).add(package.get("versionInfo") or "")
    return {name: ", ".join(sorted(versions)) for name, versions in found.items()}


def _major(version: str) -> str:
    """The first number after any epoch: `1:4.16.0-2` is 4."""
    match = re.match(r"(?:\d+:)?v?(\d+)", version)
    return match.group(1) if match else version


@dataclass
class Change:
    added: list[tuple[str, str]] = field(default_factory=list)
    removed: list[tuple[str, str]] = field(default_factory=list)
    major: list[tuple[str, str, str]] = field(default_factory=list)
    other: list[tuple[str, str, str]] = field(default_factory=list)


def diff(old: dict[str, str], new: dict[str, str]) -> Change:
    change = Change()
    for name in sorted(old.keys() | new.keys()):
        if name not in old:
            change.added.append((name, new[name]))
        elif name not in new:
            change.removed.append((name, old[name]))
        elif old[name] != new[name]:
            bump = (name, old[name], new[name])
            (change.major if _major(old[name]) != _major(new[name]) else change.other).append(bump)
    return change


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def comment(change: Change, old_digest: str, new_digest: str) -> str:
    lines = [MARKER, f"**Bill of materials**: `{old_digest}` → `{new_digest}`", ""]
    if not (change.added or change.removed or change.major or change.other):
        return "\n".join([*lines, "No package added, removed or changed.", ""])
    lines.append(
        f"**{len(change.added)} added, {len(change.removed)} removed, "
        f"{_plural(len(change.major), 'major bump', 'major bumps')}**, "
        f"{_plural(len(change.other), 'other version change', 'other version changes')}."
    )
    for title, rows in (("Added", change.added), ("Removed", change.removed)):
        if rows:
            lines += ["", f"{title}:", "", "| Package | Version |", "| --- | --- |"]
            lines += [f"| `{name}` | {version} |" for name, version in rows]
    if change.major:
        lines += ["", "Major bumps:", "", "| Package | From | To |", "| --- | --- | --- |"]
        lines += [f"| `{name}` | {old} | {new} |" for name, old, new in change.major]
    lines += ["", "A report only: nothing fails on it (docs/RUNBOOK.md, Bills of materials).", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--old-digest", required=True)
    parser.add_argument("--new-digest", required=True)
    parser.add_argument("--platform", default="linux/arm64")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    change = diff(
        packages(json.loads(args.old.read_text()), args.platform),
        packages(json.loads(args.new.read_text()), args.platform),
    )
    text = comment(change, args.old_digest, args.new_digest)
    if args.out:
        args.out.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
