#!/usr/bin/env python3
"""Say whether an app repo's Dependabot PR may merge itself on a green ci (PT-422).

    scripts/low-risk-update.py --commits <file>   # from the app repo's root, on CI's merge
                                                  # commit (fetch-depth: 2)

It may when every change is one of these, read from the files and not from the PR's text:

- a base image's new digest under the same tag (a Dockerfile's FROM lines);
- a patch update (1.2.3 to 1.2.4) of a package or a GitHub Action;
- in a uv.lock, also a minor update of a package only the dev groups need: a development tool
  or what it pulls in. Cargo.lock doesn't tell those apart, so there it is patches only;
- a package gone from a lockfile.

Anything else waits for a person: a package new to a lockfile or to what the app runs on, one
from another source, a version it can't compare (a pre-release), a uv package with a file
uploaded less than a week ago (Cargo.lock has no dates: there Dependabot's cooldown is the only
wait), a file it has no rule for (Cargo.toml, and Maven's: no lockfile says what they pull in),
or a commit that isn't Dependabot's.

--commits holds the PR's commits, one per line, tab-separated: author, committer and
whether GitHub verified the signature. Prints the reasons to wait and the dependency diff as
Markdown, and in a workflow writes `merge=true` or `merge=false` to GITHUB_OUTPUT.
"""

import argparse
import datetime as dt
import os
import re
import runpy
import tomllib
from pathlib import Path
from typing import Any

DIFF = runpy.run_path(str(Path(__file__).with_name("dependency-diff.py")))
git, show, packages, diff = DIFF["git"], DIFF["show"], DIFF["packages"], DIFF["diff"]

DEPENDABOT = (
    "dependabot[bot]\tweb-flow\ttrue"  # GitHub commits for it; a person's amend changes that
)
MIN_AGE = dt.timedelta(days=7)
DIGEST = re.compile(r"(?m)^(FROM .*@sha256:)[0-9a-f]{64}")
ACTION = re.compile(r"^(\s*(?:- )?uses: [\w./-]+)@[0-9a-f]{40} # v?(\S+)$")


def level(old: str, new: str) -> str:
    """patch, minor or major; "" for a downgrade or what isn't a plain dotted version. 0.0.x
    counts as minor: there any release may break."""
    if not all(re.fullmatch(r"\d+(\.\d+)+", v) for v in (old, new)):
        return ""
    a, b = ([int(n) for n in v.split(".")] for v in (old, new))
    if b <= a:
        return ""
    if a[0] != b[0]:
        return "major"
    return "patch" if a[1] == b[1] and b[:2] != [0, 0] else "minor"


def runtime(lock: dict[str, Any]) -> set[str]:
    """What the uv projects in the lock need outside their dev groups, all the way down."""
    needs: dict[str, set[str]] = {}
    for package in lock.get("package", []):
        groups = [
            package.get("dependencies", []),
            *package.get("optional-dependencies", {}).values(),
        ]
        needs.setdefault(package["name"], set()).update(d["name"] for g in groups for d in g)
    todo = [
        p["name"] for p in lock.get("package", []) if {"virtual", "editable"} & set(p["source"])
    ]
    if not todo:
        return set(needs)  # no project found: treat every package as one the app runs on
    found: set[str] = set()
    while todo:
        if (name := todo.pop()) not in found:
            found.add(name)
            todo += needs.get(name, ())
    return found


def entries(lock: dict[str, Any], name: str, *keys: str) -> list[Any]:
    """These keys of each of the package's entries (one name can be locked at two versions)."""
    return [[p.get(k) for k in keys] for p in lock["package"] if p["name"] == name]


def week_old(lock: dict[str, Any], name: str) -> bool:
    """Whether every file of the locked release was uploaded a week ago; no when it isn't said."""
    files = [
        file
        for wheels, sdist in entries(lock, name, "wheels", "sdist")
        for file in [*(wheels or []), *([sdist] if sdist else [])]
    ]
    limit = dt.datetime.now(dt.UTC) - MIN_AGE
    return bool(files) and all(
        "upload-time" in f and dt.datetime.fromisoformat(f["upload-time"]) <= limit for f in files
    )


def lockfile(path: str, old: str, new: str) -> list[str]:
    before, after = packages(path, old), packages(path, new)
    was_lock, lock = tomllib.loads(old), tomllib.loads(new)
    uv = path.endswith("uv.lock")
    ran, runs = (runtime(was_lock), runtime(lock)) if uv else (set(before), set(after))
    reasons = [f"the app now runs on `{n}`" for n in sorted((runs - ran) & before.keys())]
    for name, version in sorted(after.items()):
        was = before.get(name)
        if was is None:
            reasons.append(f"`{name}` {version} is new to `{path}`")
            continue
        sources = entries(was_lock, name, "source")
        if any(s not in sources for s in entries(lock, name, "source")):
            reasons.append(f"`{name}` {version} comes from another source")
            continue
        files = ("wheels", "sdist", "checksum")
        if was == version:
            if entries(was_lock, name, *files) == entries(lock, name, *files):
                continue
            if not uv:
                reasons.append(f"`{name}` {version} has another checksum")
                continue
        else:
            kind = level(was, version)
            if kind != "patch" and not (kind == "minor" and name not in ran | runs):
                what = f"a {kind} update" if kind else "not an update it can compare"
                reasons.append(f"`{name}` {was} to {version} is {what}")
                continue
        if uv and not week_old(lock, name):
            reasons.append(f"`{name}` {version} isn't known to be a week old")
    return reasons


def pyproject(path: str, old: str, new: str) -> list[str]:
    """Only the lists of dependencies may change; the lockfile says what that brings."""

    def rest(text: str) -> dict[str, Any]:
        found = tomllib.loads(text)
        found.pop("dependency-groups", None)
        for key in ("dependencies", "optional-dependencies"):
            found.get("project", {}).pop(key, None)
        return found

    return [] if rest(old) == rest(new) else [f"`{path}` changes more than its dependencies"]


def dockerfile(path: str, old: str, new: str) -> list[str]:
    same = DIGEST.sub(r"\1", old) == DIGEST.sub(r"\1", new)
    return [] if same else [f"`{path}` changes more than a base image's digest"]


def workflow(path: str, old: str, new: str) -> list[str]:
    before, after = old.splitlines(), new.splitlines()
    if len(before) != len(after):
        return [f"`{path}` changes more than the version of an action"]
    reasons = []
    for was, now in zip(before, after, strict=True):
        if was == now:
            continue
        a, b = ACTION.match(was), ACTION.match(now)
        if not a or not b or a[1] != b[1]:
            reasons.append(f"`{path}` changes more than the version of an action")
        elif level(a[2], b[2]) != "patch":
            action = a[1].split("uses: ")[1]
            reasons.append(f"`{action}` {a[2]} to {b[2]} isn't a patch update")
    return reasons


def check(path: str, old: str, new: str) -> list[str]:
    name = Path(path).name
    if not old or not new:
        return [f"`{path}` is added or deleted"]
    if name in ("uv.lock", "Cargo.lock"):
        return lockfile(path, old, new)
    if name == "pyproject.toml":
        return pyproject(path, old, new)
    if name == "Dockerfile":
        return dockerfile(path, old, new)
    if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
        return workflow(path, old, new)
    return [f"no rule reads `{path}`"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commits", type=Path, required=True)
    commits = parser.parse_args().commits.read_text().splitlines()

    base = "HEAD^1"
    reasons = []
    if not commits or any(c != DEPENDABOT for c in commits):
        reasons.append("it holds a commit that isn't Dependabot's own")
    files = git("diff", "--name-only", "--no-renames", base, "HEAD").splitlines()
    if not files:
        reasons.append("it changes no file")
    for path in files:
        reasons += check(path, show(base, path), show("HEAD", path))

    if reasons:
        print("**Waits for a person to merge it:**\n")
        print("\n".join(f"- {r}" for r in dict.fromkeys(reasons)))
    else:
        print("**Merges itself once `ci` is green:** every change is low risk.")
    text, _ = diff(base)
    print(f"\n{text}")
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a") as f:
            f.write(f"merge={'false' if reasons else 'true'}\n")


if __name__ == "__main__":
    main()
