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
- A skill: a workflow. A `scope: generic` skill keeps this repo's specifics in
  `.claude/project/<skill>.md`.
- An agent (`.claude/agents/`): what a subagent must know. Subagents don't read memory.
- A hook: a "never" that must hold without anyone remembering it.
- A memory: a fact about the owner or the project.

Prefer the layer that enforces over the one that reminds: a hook or test holds every time,
a rule holds when its paths load, prose in a skill holds when it is read and followed.
Every line in `CLAUDE.md` or an always-loaded rule costs every session, so keep each change
small (configuration is tuning, not architecture) and remove or merge a line where you can
instead of only adding one.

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
- **Time lost:** a long detour, a wrong premise acted on, a step redone.

Quote each item: the message, the command or the failing line.

## 2. Find why the setup let it happen

For each item, check the setup on `origin/main` and name which of these it was. The fix
depends on it:

| Why | Fix |
|---|---|
| **Missing:** nothing says it | Add it to the layer that fits |
| **Not loaded:** it exists but didn't reach the session (a rule's `paths:` didn't match, a skill's description lacked the phrase the owner used, a subagent's brief left it out) | Fix the trigger, the `paths:` or the agent, not the text |
| **Ignored:** it loaded but wasn't followed (buried, too long, vague) | Make it shorter and earlier, or move it up a layer to a hook or test |
| **Wrong:** it said the wrong thing, or two layers disagree | Correct it, and delete the other copy |
| **Not the setup:** the platform itself lacks a check, test or doc | A ticket through `/platform-ticket`, not a setup change |

Adding more text to fix something that wasn't loaded or was ignored only makes the setup
longer.

## 3. Decide what each item becomes

| Seen | Becomes |
|---|---|
| A skill step wrong, stale or missing | An edit to that skill (`.claude/skills/<name>/SKILL.md`, or its `.claude/project/` file for a repo specific) |
| A skill that didn't trigger | Its `description`: the kind of request it missed, in general words; not one more example phrase |
| A rule needed only in one area | A line in `.claude/rules/<area>.md`, or a new file with `paths:` |
| A "never" broken or nearly broken | A rule in `.claude/hooks/guard.py` plus a case in `tests/test_claude_hooks.py` |
| Something a subagent got wrong | Its agent file, or the brief the skill gives it |
| The same workflow done by hand 2+ times | A new skill: name, trigger phrases, steps |
| A fact about the owner or the project | A file in the session's memory directory |
| A skill not owned here (`~/.claude/skills`, a plugin) | The exact change, proposed only |

Give each item a confidence:
- **Seen once:** search past sessions for the same friction first; a match makes it twice.
  Still once: a note only. Don't change the setup for one occurrence.
- **Seen 2 or more times, a "never" broken once, or one that cost prod or hours:** propose
  a change.

Each proposed change says how it will be shown to work: a test case for a hook, the
owner's exact phrase in a description, the file that now matches a rule's `paths:`, or the
step a rerun of the session would now take.

## 4. Propose

Present one table: the quote, why (from step 2), where the change goes, the confidence and
how it's shown to work. Under it, put the exact diff for each proposed change, with the
lines it removes as well as adds. Leave out anything that only restates what a skill
already says.

## 5. Apply on the owner's yes

- **Repo changes:**
  - One PR per concern, from `origin/main` in the session's own worktree.
  - Regenerate `.claude/catalog.json` for a skill or agent change (`scripts/gen_skill_catalog.py`).
  - Run `uv run pytest -n 0` on the test files you touched.
  - Squash auto-merge, with no tool attribution. The description says it changes nothing in
    the cluster.
- **Memory files:** write them directly.
- **Tickets** (the "not the setup" items): file them through `/platform-ticket`.
- **Changes proposed only:** say where each one goes.

Report what changed, with PR links, and what was left as a note.
