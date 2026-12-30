#!/usr/bin/env python3
"""Claude Code hooks for this repo (.claude/settings.json): the "never" rules of CLAUDE.md and
.claude/rules, enforced rather than remembered.

    guard.py pre    PreToolUse: refuse or ask before a command or edit those rules forbid
    guard.py post   PostToolUse: after an edit, name what changes with it and lint the file

Reads the hook's JSON on stdin and answers with JSON on stdout. Standard library and Python
3.13 syntax only, so it runs on the laptop's python3 without uv. tests/test_claude_hooks.py
covers each rule.
"""

import json
import re
import shlex
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import Any


def _owner_name(config: Path) -> str:
    """owner.name from platform.yaml (PT-277), read without PyYAML: the hook runs on bare python3.
    A checkout from before the file says "the owner"."""
    text = config.read_text() if config.exists() else ""
    match = re.search(r"^owner:\n(?: .*\n)*? +name: *(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else "the owner"


OWNER = _owner_name(Path(__file__).resolve().parents[2] / "platform.yaml")
GIT_IS_THE_DEPLOY = (
    "CLAUDE.md: Git is the deploy. Change the cluster only through a PR; diagnose with "
    f"read-only kubectl. A hand-run incident command needs {OWNER}'s yes."
)
# kubectl verbs that only read. Anything else changes the cluster (exec and debug included).
KUBECTL_READ = {
    "get", "describe", "logs", "top", "explain", "api-resources", "api-versions",
    "version", "cluster-info", "config", "auth", "diff", "events", "wait", "port-forward",
    "kustomize", "completion", "plugin", "help",
}  # fmt: skip
KUBECTL_VALUE_FLAGS = {
    "-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-l",
    "--selector", "-o", "--output", "-f", "--filename", "-c", "--container", "-s", "--server",
}  # fmt: skip
HELM_CHANGES = {"install", "upgrade", "uninstall", "delete", "rollback"}
TAG_REF = re.compile(r"(^|:)(refs/tags/|[\w.-]+/v\d|v\d+\.\d+)")

# Paths relative to the repository root, as fnmatch patterns.
DENY_EDIT = {
    "deploy/platform/metrics-server/components.yaml": (
        ".claude/rules/metrics-server.md: components.yaml is vendored. Bump it by replacing "
        "it with the upstream release plus SHA256SUMS, never by editing it."
    ),
}
ASK_EDIT = {
    "apps/*/envs/prod.yaml": (
        f".claude/rules/charts.md: a prod.yaml change is {OWNER}'s to merge, and its pin moves "
        "only to a released digest after staging."
    ),
}
TOGETHER = [
    (("deploy/policies/*", "scripts/verify-image.sh"),
     "deploy/policies/ and scripts/verify-image.sh change together, with "
     "tests/test_admission_policies.py; the PR names the images it newly admits or refuses."),
    (("scripts/release-chart.sh", ".github/workflows/release-chart.yml"),
     "scripts/release-chart.sh and .github/workflows/release-chart.yml change together."),
    (("charts/service/*",),
     "Regenerate the service chart goldens: UPDATE=1 scripts/chart-golden.sh "
     "(a refactor leaves them byte-identical)."),
    (("scripts/gen_slo_rules.py",),
     "Regenerate the slo-rules.values.yaml fixtures: scripts/test-slo-generator.sh."),
    ((".claude/skills/*", ".claude/agents/*", ".claude/project/*"),
     "Regenerate .claude/catalog.json: scripts/gen_skill_catalog.py."),
    (("docs/RUNBOOK.md", "docs/DESIGN.md"),
     "docs/RUNBOOK.md and docs/DESIGN.md change in the same PR as what they describe."),
]  # fmt: skip


def _segments(command: str) -> list[list[str]]:
    """The command's simple commands, each as words, split on ; && || | and newlines."""
    out = []
    for part in re.split(r"\|\||&&|[;|\n]", command):
        try:
            words = shlex.split(part)
        except ValueError:
            words = part.split()
        while words and re.match(r"^\w+=", words[0]):  # FOO=bar kubectl ...
            words = words[1:]
        if words:
            out.append(words)
    return out


def _kubectl_verb(args: list[str]) -> str | None:
    i = 0
    while i < len(args):
        word = args[i]
        if word in KUBECTL_VALUE_FLAGS:
            i += 2
        elif word.startswith("-"):
            i += 1
        else:
            return word
    return None


def _check_command(command: str) -> tuple[str, str] | None:
    """("deny" | "ask", reason) for a command the rules forbid, else None."""
    for words in _segments(command):
        name = Path(words[0]).name
        args = words[1:]
        dry_run = any(a.startswith("--dry-run") for a in args)
        if name == "kubectl":
            verb = _kubectl_verb(args)
            if verb and verb not in KUBECTL_READ and not dry_run:
                return "deny", f"`kubectl {verb}` changes the cluster. {GIT_IS_THE_DEPLOY}"
        if name == "helm" and args and args[0] in HELM_CHANGES and not dry_run:
            return "deny", f"`helm {args[0]}` changes the cluster. {GIT_IS_THE_DEPLOY}"
        if name == "kind" and args[:1] == ["delete"]:
            return "ask", "`kind delete` takes down the laptop cluster prod runs on."
        if words[0].endswith("scripts/cluster.sh") or (
            name == "bash" and any(a.endswith("scripts/cluster.sh") for a in args)
        ):
            return "ask", (
                "CLAUDE.md: never run scripts/cluster.sh against the live cluster to try "
                "something; one cluster-loading step at a time across all sessions."
            )
        if words[0].endswith("scripts/release-servicemonitor.sh") or (
            name == "bash" and any(a.endswith("scripts/release-servicemonitor.sh") for a in args)
        ):
            return "ask", (
                f"scripts/release-servicemonitor.sh pushes a tag: every tag needs {OWNER}'s "
                "go-ahead naming that tag (/platform-release)."
            )
        if name == "git" and args[:1] == ["push"]:
            push = args[1:]
            force = any(
                a in ("-f", "--force") or a.startswith("--force-with-lease") or a.startswith("+")
                for a in push
            )
            to_main = any(
                a in ("main", "HEAD:main") or a.endswith(":main") or a == "+main" for a in push
            )
            if force and to_main:
                return "deny", "CLAUDE.md: never rewrite main's history."
            if to_main:
                return "ask", "main changes through a PR, not a direct push."
            if any(a in ("--tags", "--follow-tags") or TAG_REF.search(a) for a in push):
                return "ask", (
                    f"Every tag needs {OWNER}'s go-ahead naming that tag; chart versions are "
                    "immutable (/platform-release)."
                )
    return None


def _relative(file_path: str, root: Path) -> str:
    path = Path(file_path)
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _match(rel: str, pattern: str) -> bool:
    return fnmatch(rel, pattern) or fnmatch(rel, pattern + "/*")


def pre(payload: dict[str, Any], root: Path) -> dict[str, Any] | None:
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    found: tuple[str, str] | None = None
    if tool == "Bash":
        found = _check_command(tool_input.get("command", ""))
    elif "file_path" in tool_input:
        rel = _relative(tool_input["file_path"], root)
        for rules, decision in ((DENY_EDIT, "deny"), (ASK_EDIT, "ask")):
            for pattern, reason in rules.items():
                if found is None and _match(rel, pattern):
                    found = decision, reason
    if found is None:
        return None
    decision, reason = found
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }


def _checks(rel: str, root: Path) -> list[tuple[list[str], Path]]:
    """The commands CI would run on this file, each with the folder of the project it is in."""
    if rel.endswith(".sh"):
        return [(["shellcheck", "-x", rel], root)]
    if not rel.endswith(".py"):
        return []
    project, path, typed = root, rel, ("tests/",)
    if rel.startswith("tools/"):  # each tool is a project of its own, if it is Python
        _, tool, path = rel.split("/", 2)
        project, typed = root / "tools" / tool, ("app/", "tests/")
        if not (project / "pyproject.toml").exists():
            return []
    run = ["uv", "run", "--quiet"]
    checks = [
        [*run, "ruff", "check", "--output-format=concise", path],
        [*run, "ruff", "format", "--check", path],
    ]
    if path.startswith(typed):  # what CI's typecheck-paths name
        checks.append([*run, "mypy", path])
    return [(cmd, project) for cmd in checks]


def _lint(rel: str, root: Path) -> str | None:
    reports = []
    for cmd, folder in _checks(rel, root):
        try:
            done = subprocess.run(  # noqa: S603 - fixed linters on a path in this repo
                cmd, cwd=folder, capture_output=True, text=True, timeout=30, check=False
            )
        except OSError:  # no uv or shellcheck on PATH
            continue
        except subprocess.TimeoutExpired:
            continue
        report = (done.stdout + done.stderr).strip()
        if done.returncode and report:
            name = cmd[3] if cmd[0] == "uv" else cmd[0]
            reports.append(f"{name} found:\n{report[:2000]}")
    return "\n".join(reports) or None


def post(payload: dict[str, Any], root: Path, lint: bool = True) -> dict[str, Any] | None:
    file_path = (payload.get("tool_input") or {}).get("file_path")
    if not file_path:
        return None
    rel = _relative(file_path, root)
    notes = [note for patterns, note in TOGETHER if any(_match(rel, p) for p in patterns)]
    if lint and (report := _lint(rel, root)):
        notes.append(report)
    if not notes:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": "\n".join(notes),
        }
    }


def _checkout(folder: Path) -> tuple[Path, str] | None:
    """The top of the git checkout `folder` is in, and the repository its worktrees share."""
    while not folder.is_dir():  # a new file's folders may not exist yet
        folder = folder.parent
    git = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"],  # noqa: S607
        cwd=folder,
        capture_output=True,
        text=True,
        check=False,
    )
    if git.returncode:
        return None
    top, common = git.stdout.splitlines()
    return Path(top), common


def main() -> None:
    payload = json.load(sys.stdin)
    root = Path(payload.get("cwd") or ".")
    if here := _checkout(root):
        root = here[0]
        # An edit in another worktree of this repo is judged by that worktree's paths.
        file_path = (payload.get("tool_input") or {}).get("file_path")
        there = _checkout(Path(file_path).parent) if file_path else None
        if there and there[1] == here[1]:
            root = there[0]
    answer = pre(payload, root) if sys.argv[1:] == ["pre"] else post(payload, root)
    if answer:
        print(json.dumps(answer))


if __name__ == "__main__":
    main()
