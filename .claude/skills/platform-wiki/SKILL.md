---
name: platform-wiki
description: Add what was just built or explained to the platform's Confluence space PLAT. Pick the right Diátaxis page (tutorial, how-to, reference or explanation) or a new one, write in that page's style, keep it short, and link the repo files and PRs it describes. Use when Emrah says "add these to PLAT doc", "add this info on the platform doc tutorial", "i want this in the conflunce doc", "can you add this to the confluence wiki space PLAT" or "to the platform doc, add ...".
---

# Platform wiki (PLAT)

The space is for app developers. Its pages are sorted by what the reader is trying to do
(Diátaxis, which Emrah chose in PT-90: "i liked diataxis, right size"). The platform repo
is the source of truth: a page summarises and links, and it doesn't copy YAML or tables
that will go stale.

Site: consultingcem.atlassian.net (cloudId `f13d0ce1-a12f-45b4-823d-4a4524dc8f6f`), space
`PLAT` (spaceId `786434`). If the Atlassian connector isn't there, say so and stop.

## 1. Find the page

List the tree with `searchConfluence`, using
`space = "PLAT" AND type IN (page, folder, whiteboard) ORDER BY created ASC` with
`expand: ancestors`. Don't put `live_doc` in the CQL: the search refuses it.

| Section (id) | For | Fits when the new info is |
|---|---|---|
| Platform, home (786605) | what the platform gives and asks, start here, components | a new component or promise |
| Tutorials (851969) | learning by doing, once: "Your first app" (851987) | a step or shortcut in creating an app |
| How-to guides (884737) | one job each, for an app that already runs | a task an app developer does |
| Reference (786661) | looking something up: the app contract, the chart, workflows, `platform.lock`, environments | a value, input, pin or name |
| Explanation (917505) | why it works this way: how a deploy reaches prod, where the platform runs | a design reason or a comparison |
| Platform team (950273) | the team's own decisions and incidents | internal only, not for app developers |

1. Prefer adding to an existing page. Search first with `text ~ "<key word>"` in the space.
2. Make a new page only when the info is a new job, a new thing to look up, or a new
   question of why.
3. The section pages list their children with a Child pages macro, so a new child shows
   up there by itself.

## 2. Write it in the page's style

Read the target page in full, as HTML (`getConfluenceContent`, `detail: full`). Markdown
reads drop macros, so never write a markdown read back. Match the page:

- **How-to:** a one-line goal, then a `**How it works:**` paragraph, numbered
  `## 1. ...` steps with the exact commands, a "Working example:" link into an app repo,
  and `## If it doesn't work`. "Add a secret" (884754) is the model.
- **Explanation:** "This page explains ...", then `## The short version` as bullets, with
  links to the `docs/DESIGN.md` sections. Mark plans that haven't run as estimates in a
  note panel, as "Where the platform runs" (4554753) does.
- **Reference:** a short table per topic, with each row linking to where the value is
  defined.
- **Tutorial:** keep the manual steps. Put a shortcut in a section of its own (like
  "Next time: one script") with a pointer from the top. Give measured times from a real
  run, with the date.

Keep it short: add the section or rows that are new, not a rewrite. Link every repo file as
`https://github.com/easypeasyops/<repo>/blob/main/<path>`, and every PR and ticket it comes
from. Never put a secret value, a token or a Keychain entry on a page.

## 3. Publish

1. Before the first write, read the format guide: `executeRead` with
   `name: getContentFormatGuide` and `inputs: {toolName: "updateConfluencePage"}` (or
   `"createConfluencePage"`). PLAT has no space instructions
   (`hasSpaceInstructions: false`).
2. **Edit:** use `updateConfluenceContent` with node `edits` (`insertNodeAfter` or
   `replaceNode` on a `localId` from the HTML read), the `snapshotToken` from that read,
   and a `versionMessage` that says what changed and its ticket. One example:
   "Steps 7 and 9: copy from rust-hello, java-hello was removed (PT-104)". If the token is
   stale, read the page again and redo the edit.
3. **New page:** use `createConfluenceContent` with `contentType: page` (the space uses
   classic pages), an HTML body, and `parent: {spaceId: "786434", parentContentId:
   <section id>}`.
4. **Diagram:** if a diagram from the chat would help, offer a whiteboard. On his yes,
   create it under the page and embed it with
   `<a href=".../wiki/spaces/PLAT/whiteboard/<id>" data-card-appearance="embed"></a>`.
5. Read the page back (outline) to check the headings landed where you meant.

Emrah asking to add it is the go-ahead for the page you chose. Ask first only when it
could sit in two sections, or when it would change what an existing page tells app
developers to do.

Report the page title and link, whether it is new or edited, and what you added in a
line. End with `wrap_up`, offering the natural follow-up as the first button, such as
"Add a whiteboard" or "Link it from the home page".
