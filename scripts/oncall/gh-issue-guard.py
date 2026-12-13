#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# ///
"""A PreToolUse hook for the on-call run (PT-231): its `gh issue` commands reach only the app's
repo that the check set for this run (ONCALL_APP_REPO; unset or empty: no repo, so none).

The `app:` rules in allowed-tools.txt match a prefix, `gh issue <verb> --repo <repo> *`; gh
keeps the last of two `--repo` flags, and a prefix rule says nothing about what follows. So a
Bash command that runs `gh issue` is refused (exit 2, the reason on stderr for the model)
unless it is one plain command: `gh issue ...` first, exactly one `--repo`/`-R`, naming that
repo, and no `;`, `&`, `|`, `<`, `>` or newline outside quotes, nor `$(`, `${` or a backtick
outside single quotes.

A `curl` command is refused too unless it is exactly `curl -s <url>`, one plain command: the
read rules match a prefix, so `curl -s http://prometheus.../api/v1/x -o <file>` (or `-X`,
`-d`) would pass them and write a file or send a request (found 2026-12-12, PT-227's rules).
Any other command passes through to the permission rules.
"""

import json
import os
import re
import shlex
import sys


def shell_tricks(command: str) -> str | None:
    """The first character that chains, redirects or substitutes, outside its quotes."""
    quote = ""
    for i, char in enumerate(command):
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char in "`" or command.startswith(("$(", "${"), i):
            return command[i : i + 2] if char == "$" else char
        elif quote == '"':
            quote = "" if char == '"' and command[i - 1] != "\\" else quote
        elif char in "'\"":
            quote = char
        elif char in ";&|<>\n":
            return char
    return None


def curl_refusal(command: str) -> str | None:
    """Why a curl command is refused, or None: only `curl -s <url>`, nothing else."""
    trick = shell_tricks(command)
    if trick:
        return f"one plain curl command only: {trick!r} outside quotes"
    try:
        words = shlex.split(command)
    except ValueError as error:
        return f"unparsable: {error}"
    if len(words) != 3 or words[:2] != ["curl", "-s"] or words[2].startswith("-"):
        return "only `curl -s '<url>'`: no other flags, no output file"
    return None


def refusal(command: str, repo: str) -> str | None:
    """Why the command is refused, or None."""
    if re.search(r"\bcurl\b", command) and not command.lstrip().startswith("gh issue"):
        return curl_refusal(command)  # a gh issue body may say curl: its own check follows
    if not re.search(r"\bgh\b.*\bissue\b", command, re.S):
        return None
    if not repo:
        return "this run has no app repo: no gh issue command"
    trick = shell_tricks(command)
    if trick:
        return f"one plain gh issue command only: {trick!r} outside quotes"
    try:
        words = shlex.split(command)
    except ValueError as error:
        return f"unparsable: {error}"
    if words[:2] != ["gh", "issue"]:
        return "the command must start with `gh issue`"
    named = []
    for i, word in enumerate(words):
        if word in ("--repo", "-R"):
            named.append(words[i + 1] if i + 1 < len(words) else "")
        elif word.startswith("--repo="):
            named.append(word.removeprefix("--repo="))
        elif word.startswith("-R") and not word.startswith("--"):
            named.append(word.removeprefix("-R").removeprefix("="))
    if len(named) != 1:
        return f"exactly one --repo/-R, not {len(named)}"
    if named[0] != repo:
        return f"--repo must be {repo}, not {named[0]}"
    return None


def main() -> None:
    event = json.load(sys.stdin)
    command = str(event.get("tool_input", {}).get("command", ""))
    why = refusal(command, os.environ.get("ONCALL_APP_REPO", ""))
    if why:
        print(f"Refused by the on-call guard (PT-231): {why}.", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
