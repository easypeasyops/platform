#!/usr/bin/env python3
"""What changed between two releases' bills of materials, as Markdown for a PR comment (PT-261).

    scripts/sbom-diff.py <old.json> <new.json> --old-digest <d> --new-digest <d> \\
        [--platform linux/arm64] [--out <file>] [--vulns <trivy.json> --policy <policy.json>
        [--findings-out <file>] [--fail-on nothing|findings]]

Each file is what `docker buildx imagetools inspect <image>@<digest> --format '{{ json .SBOM
}}'` prints for an app release built with BuildKit's `sbom: true` (links' release.yml): an
SPDX 2.3 document per platform, or the one document of a single-platform image. It reads
linux/arm64, the laptop's kind node, by default.
A package is its purl without version or qualifiers (`pypi/protobuf`, `deb/debian/login`),
so the same name in two ecosystems stays two packages and a qualifier alone changing
(Debian's point release) is no change. A name listed more than once (pip in the base image
and in the venv) keeps all its versions. The comment lists packages added, removed and
major-bumped (the version's first number, after any epoch, went up or down) and counts the
other version changes.

Given Trivy's scan of the new document (--vulns) and scripts/sbom-policy.yaml as JSON
(--policy), it also checks the packages added or changed (PT-307): a critical CVE with a fix
available, or a licence outside the policy's allowlist, is a finding, unless the policy lists
it as an exception. Findings go in the comment and, one per line, to --findings-out; the
script still exits 0, and the workflow decides whether they fail the job (--fail-on).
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

# Ecosystems whose licence isn't checked: an OS package declares every licence in its
# copyright file, and a generic one (the interpreter) none.
UNCHECKED_LICENCES = ("deb/", "apk/", "rpm/", "generic/")


def _key(purl: str) -> str:
    """pkg:<type>/<namespace>/<name>@<version>?<qualifiers> without version or qualifiers."""
    return urllib.parse.unquote(purl.removeprefix("pkg:").split("@")[0].split("?")[0])


def _purl(package: dict[str, Any]) -> str:
    """A package's first purl, or ""."""
    refs = package.get("externalRefs") or []
    return next((r["referenceLocator"] for r in refs if r.get("referenceType") == "purl"), "")


def _spdx(document: dict[str, Any] | None, platform: str) -> dict[str, Any]:
    """One platform's SPDX document. A multi-platform image's bill of materials is keyed by
    platform; a single-platform image's is the one document itself (PT-317)."""
    if not document:
        raise SystemExit("sbom-diff: no bill of materials (was the image built with sbom: true?)")
    if "SPDX" in document:
        return dict(document["SPDX"])
    if platform not in document:
        raise SystemExit(f"sbom-diff: no {platform} in the bill of materials: {sorted(document)}")
    return dict(document[platform]["SPDX"])


def _purled(document: dict[str, Any], platform: str) -> list[tuple[str, dict[str, Any]]]:
    """(key, package) for one platform's SPDX document. Entries without a purl (the
    document's own) are left out."""
    found = []
    for package in _spdx(document, platform)["packages"]:
        if purl := _purl(package):
            found.append((_key(purl), package))
    return found


OS_PACKAGES = ("deb", "apk", "rpm")


def trivy_input(
    document: dict[str, Any], platform: str = "linux/arm64"
) -> tuple[dict[str, Any], str]:
    """One platform's SPDX document for `trivy sbom`, and its `--distro` (`debian/13.8`).
    BuildKit's document names no operating system, so Trivy needs the distro, which the OS
    packages' purls carry (`distro=debian-13.8`); and Trivy refuses a document with two kinds
    of OS package, so a stray one (an rpm a wheel vendors) is left out."""
    spdx = _spdx(document, platform)
    kind, distro = "", ""
    for package in spdx["packages"]:
        found = re.match(r"pkg:([a-z]+)/.*[?&]distro=([^&]+)-([^-&]+)", _purl(package))
        if found and found.group(1) in OS_PACKAGES:
            kind, distro = found.group(1), f"{found.group(2)}/{found.group(3)}"
            break
    types = [_purl(package).removeprefix("pkg:").split("/")[0] for package in spdx["packages"]]
    kept = [
        package
        for package, type_ in zip(spdx["packages"], types, strict=True)
        if type_ == kind or type_ not in OS_PACKAGES
    ]
    return {**spdx, "packages": kept}, distro


def packages(document: dict[str, Any], platform: str = "linux/arm64") -> dict[str, str]:
    """{package: version} for one platform's SPDX document."""
    found: dict[str, set[str]] = {}
    for name, package in _purled(document, platform):
        found.setdefault(name, set()).add(package.get("versionInfo") or "")
    return {name: ", ".join(sorted(versions)) for name, versions in found.items()}


def licences(document: dict[str, Any], platform: str = "linux/arm64") -> dict[str, set[str]]:
    """{package: its declared licence expressions}, for the ecosystems whose licence is
    checked and the packages that declare one."""
    found: dict[str, set[str]] = {}
    for name, package in _purled(document, platform):
        licence = package.get("licenseDeclared") or ""
        if name.startswith(UNCHECKED_LICENCES) or licence in ("", "NOASSERTION", "NONE"):
            continue
        found.setdefault(name, set()).add(licence)
    return found


def licence_allowed(expression: str, allowed: set[str]) -> bool:
    """Whether an SPDX expression is met by the allowed ids: OR takes any side, AND (which
    binds tighter) both, `X WITH <exception>` is judged on X. A malformed one is not."""
    tokens = re.findall(r"[()]|[^\s()]+", expression)
    ids = {licence.casefold() for licence in allowed}
    pos = 0

    def term() -> bool:
        nonlocal pos
        word = tokens[pos]
        pos += 1
        if word == "(":
            value = either()
            if tokens[pos] != ")":
                raise IndexError
            pos += 1
            return value
        if word in ("AND", "OR", "WITH", ")"):
            raise IndexError
        if pos < len(tokens) and tokens[pos] == "WITH":
            pos += 2
        return word.casefold() in ids

    def both() -> bool:
        nonlocal pos
        value = term()
        while pos < len(tokens) and tokens[pos] == "AND":
            pos += 1
            value = term() and value
        return value

    def either() -> bool:
        nonlocal pos
        value = both()
        while pos < len(tokens) and tokens[pos] == "OR":
            pos += 1
            value = both() or value
        return value

    try:
        value = either()
    except IndexError:
        return False
    return value and pos == len(tokens)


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


def findings(
    change: Change,
    declared: dict[str, set[str]],
    vulns: dict[str, Any],
    policy: dict[str, Any],
) -> list[str]:
    """What fails the check in the packages added or changed: a critical CVE with a fix in
    Trivy's JSON, a licence outside the allowlist, less the policy's exceptions."""
    checked = {row[0] for row in (*change.added, *change.major, *change.other)}
    excepted = {
        (entry["package"], entry.get("cve") or entry.get("licence"))
        for entry in policy.get("exceptions") or []
    }
    allowed = set(policy["licences"]["allowed"])
    found = set()
    for result in vulns.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            name = _key((vuln.get("PkgIdentifier") or {}).get("PURL") or "")
            if (
                name in checked
                and vuln.get("Severity") == "CRITICAL"
                and vuln.get("FixedVersion")
                and (name, vuln["VulnerabilityID"]) not in excepted
            ):
                found.add(
                    f"{name} {vuln.get('InstalledVersion')}: {vuln['VulnerabilityID']} "
                    f"is critical, fixed in {vuln['FixedVersion']}"
                )
    for name in checked & declared.keys():
        for licence in declared[name]:
            if not licence_allowed(licence, allowed) and (name, licence) not in excepted:
                found.add(f"{name}: licence {licence} is not on the allowlist")
    return sorted(found)


def _checks(found: list[str], fail_on: str) -> list[str]:
    if not found:
        return [
            "No critical CVE with a fix and no licence outside the allowlist in the packages "
            "added or changed.",
            "",
        ]
    verdict = (
        "Any of these fails this job"
        if fail_on == "findings"
        else "A report only: this job's `fail-on` is `nothing`, so these fail nothing"
    )
    return [
        "**Checks**: a critical CVE with a fix, or a licence outside the allowlist, in the "
        "packages added or changed:",
        "",
        *[f"- {line}" for line in found],
        "",
        f"{verdict} (docs/RUNBOOK.md, Bills of materials: an exception goes in "
        "scripts/sbom-policy.yaml).",
        "",
    ]


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def comment(
    change: Change,
    old_digest: str,
    new_digest: str,
    findings: list[str] | None = None,
    fail_on: str = "nothing",
) -> str:
    """The PR comment; with `findings` (a list, even empty) the checks' outcome too."""
    lines = [MARKER, f"**Bill of materials**: `{old_digest}` → `{new_digest}`", ""]
    checks = [] if findings is None else _checks(findings, fail_on)
    if not (change.added or change.removed or change.major or change.other):
        return "\n".join([*lines, "No package added, removed or changed.", "", *checks])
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
    if findings is None:
        lines += [
            "",
            "A report only: nothing fails on it (docs/RUNBOOK.md, Bills of materials).",
            "",
        ]
    else:
        lines += ["", *checks]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--old-digest", required=True)
    parser.add_argument("--new-digest", required=True)
    parser.add_argument("--platform", default="linux/arm64")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--vulns", type=Path, help="Trivy's JSON for the new document")
    parser.add_argument("--policy", type=Path, help="scripts/sbom-policy.yaml, as JSON")
    parser.add_argument("--findings-out", type=Path, help="appends each finding as a line")
    parser.add_argument("--fail-on", choices=("nothing", "findings"), default="nothing")
    args = parser.parse_args()
    new = json.loads(args.new.read_text())
    change = diff(
        packages(json.loads(args.old.read_text()), args.platform), packages(new, args.platform)
    )
    found = None
    if args.vulns and args.policy:
        found = findings(
            change,
            licences(new, args.platform),
            json.loads(args.vulns.read_text()),
            json.loads(args.policy.read_text()),
        )
        if args.findings_out:
            with args.findings_out.open("a") as out:
                out.writelines(f"{line}\n" for line in found)
    text = comment(change, args.old_digest, args.new_digest, found, args.fail_on)
    if args.out:
        args.out.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
