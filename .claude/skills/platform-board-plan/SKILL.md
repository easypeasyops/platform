---
name: platform-board-plan
description: Plan the PT board in Jira. Set each open ticket's priority from what the ticket and the repo say today, put what can be worked on now in the sprint, and report it as a table. Use when Emrah says "plan the board", "prioritise the PT board", "reprioritise the backlog", "what goes in the next sprint" or "groom the board". Not for a read-only brief of the sprint (/platform-sprint-brief) or one ticket (/platform-ticket).
---

# Plan the PT board

The board is project `PT` on consultingcem.atlassian.net, through the Atlassian connector.
If the connector isn't there, say so and stop. The board shows only the tickets in a
started sprint, so a ticket's status alone doesn't put it on the board.

## 1. Every ticket that isn't Done

`project = PT AND statusCategory != Done ORDER BY priority DESC`. For each one, read its
comments (`listJiraIssueComments`) and find its PR
(`gh pr list --repo easypeasyops/platform --state all --search "PT-<n>"`), then set its
priority from what is true today, not from its age:

- **Highest / High:** a risk to prod or to security that exists now, something an app or
  another ticket is blocked on, or work already in progress.
- **Medium:** wanted next, nothing blocks it.
- **Low:** parked, or waiting on a decision or an event that hasn't happened.

## 2. The sprint

Put what can be worked on now in the sprint, highest priority first, and no more than the
sprint can finish. Parked and waiting tickets stay in the backlog. Starting, closing or
renaming a sprint is Emrah's call: propose it, don't do it. A new ticket needs his yes too
(`/platform-ticket`).

## 3. Report

A table: ticket, priority (and what it was), sprint or backlog, why in a few words. Then
name any ticket whose status looks wrong (its PR merged but it is still In Progress), and a
parked one you would unpark if Emrah decided. End with `wrap_up`, offering the first
ticket to start (`/platform-ticket`) as the first button.
