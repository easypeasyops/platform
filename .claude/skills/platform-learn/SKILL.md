---
name: platform-learn
scope: generic
stage: document
description: Turn what went wrong or got repeated in a platform session into exact changes to the setup that would have prevented it (a skill step, a path-scoped rule, a hook, a memory, or a new skill), and apply them on the owner's yes. Use when they say "what did we learn", "learn from this session", "improve the skills from this", "retro this ticket" or "/platform-learn", and at the end of /platform-ticket-work when the session hit friction.
---

# Learn from a session

The owner and the Atlassian values, from `platform.yaml` as this skill loads:

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

The setup has layers with separate jobs, so put each lesson in the one that fits it:
- `CLAUDE.md`: only what every session needs.
- `.claude/rules/*.md` with `paths:`: what applies to one area of the repo.
- A skill: a workflow.
- A hook: a "never" that must hold without anyone remembering it.
- A memory: a fact about the owner or the project.

Keep each change small: configuration is tuning, not architecture.

## 1. Gather the friction

Start with this conversation. For "the last ticket" or "this week", search past sessions instead
(`mcp__ccd_session_mgmt__search_session_transcripts`; without it, say only this
conversation was read); don't read whole transcripts. Look for:
- **A correction from the owner:** "no", "don't", "I said", "again", a rejected tool call, or an
  answer they had to give twice.
- **A hook refusal or ask** from `.claude/hooks/guard.py` or an agent's guard.
- **A wrong skill step:** a skill step that was wrong, stale or missing, or a step you skipped
  because it no longer fit.
- **A prompt repeated by hand,** or a workflow done twice with no skill for it.
- **A CI failure or rerun** whose cause a check, rule or test could have caught earlier.

Quote each item: the message, the command or the failing line.

## 2. Decide what each item becomes

| Seen | Becomes |
|---|---|
| A skill step wrong, stale or missing | An edit to that skill (`.claude/skills/<name>/SKILL.md`) |
| A rule needed only in one area | A line in `.claude/rules/<area>.md`, or a new file with `paths:` |
| A "never" broken or nearly broken | A rule in `.claude/hooks/guard.py` plus a case in `tests/test_claude_hooks.py` |
| The same workflow done by hand 2+ times | A new skill: name, trigger phrases, steps |
| A fact about the owner or the project | A memory file (global CLAUDE.md, "Memory") |
| A skill not owned here (`~/.claude/skills`, a plugin) | The exact change, proposed only |

Give each item a confidence:
- **Seen once:** a note only. Don't change the setup for one occurrence.
- **Seen 2 or more times, or a "never" broken once:** propose a change.

Before proposing, check that the change isn't there already: read the current skill, rule or
hook on `origin/main`.

## 3. Propose

Present one table: the quote, where the change goes, and the confidence. Under it, put the
exact diff for each proposed change. Leave out anything that only restates what a skill
already says.

## 4. Apply on the owner's yes

- **Repo changes:**
  - One PR per concern, from `origin/main` in the session's own worktree.
  - Regenerate `.claude/catalog.json` for a skill or agent change (`scripts/gen_skill_catalog.py`).
  - Run `uv run pytest -n 0` on the test files you touched.
  - Squash auto-merge, with no tool attribution. The description says it changes nothing in
    the cluster.
- **Memory files:** write them directly.
- **Changes proposed only:** say where each one goes.

Report what changed, with PR links, and what was left as a note.
