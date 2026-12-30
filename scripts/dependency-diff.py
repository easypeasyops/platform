#!/usr/bin/env python3
"""List what a pull request adds to, removes from and changes in the dependency tree (PT-211).

    scripts/dependency-diff.py   # from the repo root, on CI's merge commit (fetch-depth: 2)

Reads the lockfiles the change touches, at the merge commit's first parent (main as it was)
and at the merge commit: every uv.lock and Cargo.lock (each package, transitive ones
included) and every .terraform.lock.hcl (each provider). Prints the diff as Markdown, and in
a workflow writes `added=<n>` to GITHUB_OUTPUT: the packages new to a lockfile, which
dependabot-auto-merge.yml won't auto-merge.

Not GitHub's dependency review: that needs the repo's dependency graph turned on.
"""

import os
import re
import subprocess
import tomllib

PROVIDER = re.compile(r'^provider "([^"]+)" \{\s*version\s*=\s*"([^"]+)"', re.M)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def show(ref: str, path: str) -> str:
    """The file at ref, or "" where it doesn't exist (a new or deleted lockfile)."""
    found = subprocess.run(["git", "show", f"{ref}:{path}"], capture_output=True, text=True)
    return found.stdout if found.returncode == 0 else ""


def packages(path: str, text: str) -> dict[str, str]:
    """Each package's version; one name locked at several versions (by marker) lists them all."""
    if path.endswith(".terraform.lock.hcl"):
        return dict(PROVIDER.findall(text))
    found: dict[str, list[str]] = {}
    for package in tomllib.loads(text).get("package", []):
        found.setdefault(package["name"], []).append(package.get("version", "?"))
    return {name: ", ".join(sorted(versions)) for name, versions in found.items()}


def lockfiles(base: str) -> list[str]:
    changed = git("diff", "--name-only", base, "HEAD").split()
    return [p for p in changed if p.endswith(("uv.lock", "Cargo.lock", ".terraform.lock.hcl"))]


def diff(base: str) -> tuple[str, int]:
    lines: list[str] = []
    added = 0
    for path in lockfiles(base):
        old, new = packages(path, show(base, path)), packages(path, show("HEAD", path))
        lines += [f"**`{path}`**", "", "| | Package | Before | After |", "|---|---|---|---|"]
        for name in sorted(old.keys() | new.keys()):
            if old.get(name) == new.get(name):
                continue
            kind = "added" if name not in old else "removed" if name not in new else "changed"
            added += kind == "added"
            lines.append(f"| {kind} | `{name}` | {old.get(name, '')} | {new.get(name, '')} |")
        lines.append("")
    if not lines:
        return "No lockfile changes.\n", 0
    return "\n".join(lines), added


def main() -> None:
    merge = len(git("rev-list", "--parents", "-n", "1", "HEAD").split()) == 3
    text, added = diff("HEAD^1" if merge else "HEAD")
    print(text)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a") as f:
            f.write(f"added={added}\n")


if __name__ == "__main__":
    main()
