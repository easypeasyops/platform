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

`gh pr` (PT-242) is held to the same: `gh pr list` and `gh pr view` on that repo, and one
`gh pr create --repo <ONCALL_PLATFORM_REPO>` (the `alone:` revert's PR; the permission rules
decide whether this run has it). Every other `gh pr` subcommand or repo is refused.

A `curl` command is refused too unless it is exactly `curl -s <url>`, one plain command: the
read rules match a prefix, so `curl -s http://prometheus.../api/v1/x -o <file>` (or `-X`,
`-d`) would pass them and write a file or send a request (found 2026-12-12, PT-227's rules).
So is a `git log` or `git show` (PT-242) that isn't one plain command or has `--output`
(which writes a file), however abbreviated.
Any other command passes through to the permission rules.
"""

import json
import os
import re
import shlex
import sys

PR_READS = ("list", "view")


def shell_tricks(command: str) -> str | None:
    """The first character that chains, redirects or substitutes, outside its quotes, or a
    `$` or `{` outside any quotes: shlex doesn't see bash's `$'...'` or brace expansion, so
    `git log $'--output=x'` or `{--repo,other/x}` would pass as one harmless word. A
    backslash outside single quotes escapes the next character, as in bash: `"x\\\\"` ends
    its string and `\\"` outside quotes opens none; a backslash before a newline (a line
    continuation) is refused (PT-322)."""
    quote = ""
    escaped = False
    for i, char in enumerate(command):
        if escaped:
            escaped = False
        elif quote == "'":
            quote = "" if char == "'" else quote
        elif char in "`" or command.startswith(("$(", "${"), i):
            return command[i : i + 2] if char == "$" else char
        elif command.startswith("\\\n", i):  # bash joins the lines, shlex keeps the newline
            return "\\\n"
        elif char == "\\":
            escaped = True
        elif quote == '"':
            quote = "" if char == '"' else quote
        elif char in "'\"":
            quote = char
        elif char in ";&|<>\n${":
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


def git_read_refusal(command: str) -> str | None:
    """Why a git log/show command is refused, or None: one plain command, no --output."""
    trick = shell_tricks(command)
    if trick:
        return f"one plain git log/show command only: {trick!r} outside quotes"
    try:
        words = shlex.split(command)
    except ValueError as error:
        return f"unparsable: {error}"
    if words[:2] not in (["git", "log"], ["git", "show"]):
        return "the command must start with `git log` or `git show`"
    for word in words[2:]:
        option = word.partition("=")[0]
        if len(option) > 2 and ("--output".startswith(option) or option.startswith("--output")):
            return "no --output: it writes a file"
    return None


def gh_refusal(command: str, repo: str) -> str | None:
    """Why a gh issue/pr command is refused, or None."""
    trick = shell_tricks(command)
    if trick:
        return f"one plain gh issue/pr command only: {trick!r} outside quotes"
    try:
        words = shlex.split(command)
    except ValueError as error:
        return f"unparsable: {error}"
    if words[:3] == ["gh", "pr", "create"]:
        # the alone revert's PR: platform.yaml's repo, which the check sets (PT-279)
        allowed = os.environ.get("ONCALL_PLATFORM_REPO", "")
    elif words[:2] == ["gh", "pr"]:
        if words[2:3] and words[2] not in PR_READS:
            return f"gh pr {words[2]}: only gh pr list and view"
        allowed = repo
    elif words[:2] == ["gh", "issue"]:
        allowed = repo
    else:
        return "the command must start with `gh issue` or `gh pr`"
    if not allowed and words[:3] == ["gh", "pr", "create"]:
        return "no ONCALL_PLATFORM_REPO for this run: no gh pr create"
    if not allowed:
        return "this run has no app repo: no gh issue or gh pr command"
    for word in words[2:]:
        if re.match(r"(https?://|github\.com/)|[\w.-]+/[\w.-]+#\d+$", word):
            return f"{word}: name the issue or PR by its number (a URL picks its own repo)"
        if words[2:3] == ["list"] and re.search(r"\b(repo|org|user|owner):", word):
            return f"{word}: no repo:/org:/user:/owner: in a search (it widens the list)"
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
    if named[0] != allowed:
        return f"--repo must be {allowed}, not {named[0]}"
    return None


def refusal(command: str, repo: str) -> str | None:
    """Why the command is refused, or None. A command that starts with gh issue/pr, git
    log/show or curl gets that check (a gh body may say curl); any other that runs one of
    them anywhere (chained, or after a prefix) gets that check too, which refuses it."""
    first = command.split()[:2]
    if first in (["gh", "issue"], ["gh", "pr"]):
        return gh_refusal(command, repo)
    if first in (["git", "log"], ["git", "show"]):
        return git_read_refusal(command)
    if first[:1] == ["curl"]:
        return curl_refusal(command)
    if re.search(r"\bgh\b.*\b(issue|pr)\b", command, re.S):
        return gh_refusal(command, repo)
    if re.search(r"\bgit\s+(log|show)\b", command):
        return git_read_refusal(command)
    if re.search(r"\bcurl\b", command):
        return curl_refusal(command)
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
