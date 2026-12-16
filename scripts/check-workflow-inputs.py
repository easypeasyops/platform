#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Refuse a contract step that apps haven't migrated past (PT-311).

    scripts/check-workflow-inputs.py --base <dir> [--head <dir>] [--apps <dir>]

Compares the `workflow_call` inputs of every reusable-*.yml in --base (main's) with --head's
(this change's, default .github/workflows). For each input removed, or newly required, and
each reusable workflow removed, it reads every app's .github/workflows/ci.yml and fails when
a job calling that workflow still passes the removed input, or doesn't pass the required one:
the app's next lock move would go red (CLAUDE.md: expand, migrate, contract). It names the
app, the line and the app's platform.lock commit.

The apps are the org's repos holding a platform.lock (ztest-* left out), read with gh; or,
with --apps, <dir>/<app>/platform.lock and <dir>/<app>/ci.yml. An app it can't read is a
warning, not a pass. Each break is a GitHub error, and the exit is 1.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG = yaml.safe_load((ROOT / "platform.yaml").read_text())
ORG, REPO = CONFIG["github"]["org"], CONFIG["github"]["repo"]
USES = re.compile(rf"^{re.escape(ORG)}/{re.escape(REPO)}/\.github/workflows/(reusable-[^@]+)@")


def inputs(path: Path) -> dict[str, bool] | None:
    """Each input's name and whether it is required; None when the file doesn't exist."""
    if not path.is_file():
        return None
    doc = yaml.safe_load(path.read_text())
    on = doc.get("on", doc.get(True))  # PyYAML reads a bare `on` key as True
    call = on.get("workflow_call") if isinstance(on, dict) else None
    return {
        k: bool((v or {}).get("required")) for k, v in ((call or {}).get("inputs") or {}).items()
    }


def changes(base: Path, head: Path) -> dict[str, tuple[set[str], set[str]] | None]:
    """Per workflow: (inputs removed, inputs newly required), or None when it is removed."""
    out: dict[str, tuple[set[str], set[str]] | None] = {}
    for path in sorted(base.glob("reusable-*.yml")):
        old, new = inputs(path), inputs(head / path.name)
        if old is None:
            continue
        if new is None:
            out[path.name] = None
            continue
        removed = set(old) - set(new)
        required = {k for k, req in new.items() if req and not old.get(k)}
        if removed or required:
            out[path.name] = (removed, required)
    return out


def read(path: Path) -> str | None:
    return path.read_text() if path.is_file() else None


def gh(path: str) -> str | None:
    """A file from the GitHub API; None on 404, and an exception on any other failure."""
    done = subprocess.run(
        ["gh", "api", path, "-H", "Accept: application/vnd.github.raw"],
        capture_output=True,
        text=True,
    )
    if done.returncode == 0:
        return done.stdout
    if "HTTP 404" in done.stderr:
        return None
    raise RuntimeError(done.stderr.strip())


def apps(local: Path | None) -> dict[str, tuple[str, str | None]]:
    """Each app's platform.lock and ci.yml (None when it can't be read)."""
    if local:
        return {
            d.name: ((d / "platform.lock").read_text(), read(d / "ci.yml"))
            for d in sorted(local.iterdir())
            if (d / "platform.lock").is_file()
        }
    names = json.loads(
        subprocess.run(
            [
                "gh",
                "repo",
                "list",
                ORG,
                "--no-archived",
                "-L",
                "500",
                "--json",
                "name",
                "-q",
                "[.[].name]",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    found: dict[str, tuple[str, str | None]] = {}
    for name in sorted(n for n in names if not n.startswith("ztest-") and n != REPO):
        try:
            lock = gh(f"repos/{ORG}/{name}/contents/platform.lock")
            if lock is None:
                continue  # not an app
            ci = gh(f"repos/{ORG}/{name}/contents/.github/workflows/ci.yml")
        except RuntimeError as err:
            print(f"::warning::{name}: can't read it ({err}); not checked")
            continue
        found[name] = (lock, ci)
    return found


def calls(ci: str) -> list[tuple[str, int, dict[str, int]]]:
    """Each job calling a platform reusable workflow: file, `uses:` line, `with:` keys' lines."""
    found = []
    root = yaml.compose(ci)
    jobs = next((v for k, v in root.value if k.value == "jobs"), None) if root else None
    for _, job in jobs.value if jobs else []:
        fields = {k.value: v for k, v in job.value}
        match = USES.match(str(getattr(fields.get("uses"), "value", "")))
        if match:
            with_ = fields.get("with")
            keys = {k.value: k.start_mark.line + 1 for k, _ in (with_.value if with_ else [])}
            found.append((match[1], fields["uses"].start_mark.line + 1, keys))
    return found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, default=ROOT / ".github/workflows")
    parser.add_argument("--apps", type=Path)
    args = parser.parse_args()

    changed = changes(args.base, args.head)
    if not changed:
        print("No reusable workflow input removed or newly required.")
        return 0
    ci_yml = ".github/workflows/ci.yml"
    errors = []
    for app, (lock, ci) in apps(args.apps).items():
        if ci is None:
            print(f"::warning::{app}: can't read {ci_yml}; not checked")
            continue
        pin = next((w for w in lock.split() if w.startswith(f"{ORG}/{REPO}@")), "no pin")
        found = []
        for workflow, uses_line, keys in calls(ci):
            if workflow not in changed:
                continue
            change = changed[workflow]
            if change is None:
                found.append(f"{ci_yml}:{uses_line} calls {workflow}, which this change removes")
                continue
            removed, required = change
            found += [
                f"{ci_yml}:{keys[k]} sends {k} to {workflow}, which this change removes"
                for k in sorted(removed & set(keys))
            ]
            found += [
                f"{ci_yml}:{uses_line} doesn't send {k}, which {workflow} now requires"
                for k in sorted(required - set(keys))
            ]
        errors += [f"{app} {f} (platform.lock: {pin})" for f in found]
    for e in errors:
        print(f"::error::{e}")
    if not errors:
        print("Every app's ci.yml matches the changed inputs: " + ", ".join(sorted(changed)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
