#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml"]
# ///
"""Generate deploy/platform/bootstrap-check/expected.json: what git says the live
platform-bootstrap Application holds (PT-286), for the bootstrap check's CronJob, which has
the standard library only and no checkout.

Run from the repository root:

    scripts/gen_bootstrap_expected.py            # write it
    scripts/gen_bootstrap_expected.py --check    # exit 1 if it is stale

From deploy/argocd/platform-bootstrap.yaml, its spec as scripts/cluster.sh applies it, less
what cluster.sh sets per cluster (source.targetRevision, source.helm.valuesObject). From
platform.yaml, the repo URL. From cluster.sh's root_params, the root parameters: those it
always passes (each with its value where git fixes it, else null) and those it passes on a
condition (an `if` line, and `profile`). tests/test_bootstrap_check.py fails on a stale file.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "deploy/platform/bootstrap-check/expected.json"


def expected(root: Path = ROOT) -> dict[str, Any]:
    github = yaml.safe_load((root / "platform.yaml").read_text())["github"]
    url = f"https://github.com/{github['org']}/{github['repo']}.git"
    spec = yaml.safe_load((root / "deploy/argocd/platform-bootstrap.yaml").read_text())["spec"]
    spec["source"]["repoURL"] = url
    del spec["source"]["targetRevision"], spec["source"]["helm"]["valuesObject"]
    script = (root / "scripts/cluster.sh").read_text()
    start = script.index("\nroot_params() {")
    body = script[start : script.index("\n}\n", start)]
    required: dict[str, str | None] = {}
    optional = ["profile"]  # platform() adds it with a PROFILE
    for line in body.splitlines():
        # A value may be a shell variable spliced in ('"$X"'), as on an optional line.
        names = re.findall(r'\{"name":"([\w.-]+)","value":"([^"]*)"', line)
        if line.strip().startswith("if "):
            optional += [name for name, _ in names]
        else:
            required |= {name: None if value == "%s" else value for name, value in names}
    # Fail rather than miss one: a parameter left out here is one the check calls stale.
    if "arch" not in required or "revision" not in required:
        raise ValueError("cluster.sh: root_params' printf no longer reads as this parses it")
    for name, var in (("org", "$org"), ("repoURL", "$url")):
        if f'{{name: "{name}", value: {var}, forceString: true}}' not in body:
            raise ValueError(f"cluster.sh: root_params no longer passes {name} as this parses it")
    required |= {"org": github["org"], "repoURL": url}
    return {"spec": spec, "repoURL": url, "required": required, "optional": sorted(optional)}


def render(root: Path = ROOT) -> str:
    return json.dumps(expected(root), indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is stale")
    text = render()
    if parser.parse_args().check:
        if OUT.read_text() != text:
            print(f"{OUT.relative_to(ROOT)} is stale: run scripts/gen_bootstrap_expected.py")
            return 1
        return 0
    OUT.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
