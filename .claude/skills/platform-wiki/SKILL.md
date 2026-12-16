---
name: platform-wiki
stage: document
description: Add what was just built or explained to the platform's Confluence space PLAT. Pick the right Diátaxis page (tutorial, how-to, reference or explanation) or a new one, write in that page's style, keep it short, and link the repo files and PRs it describes. Use when the owner says "add these to PLAT doc", "add this info on the platform doc tutorial", "i want this in the conflunce doc", "can you add this to the confluence wiki space PLAT" or "to the platform doc, add ...".
---

# Platform wiki

The space is for app developers, sorted by what the reader is trying to do (Diátaxis,
PT-90). The repo is the source of truth: a page summarises and links; it doesn't copy YAML
or tables that will go stale.

The Atlassian values and the owner, from `platform.yaml` as this skill loads (PT-274, PT-277):

!`cat "$(git rev-parse --show-toplevel)/platform.yaml"`

In commands below, `<org>` is `github.org` and `<platform>` is `<github.org>/<github.repo>` (PT-279), `<space>` is `atlassian.space`.

Site `atlassian.site` (cloudId `atlassian.cloudId`), space `atlassian.space` (spaceId
`atlassian.spaceId`). Without the Atlassian connector, say so and stop. Make its
calls one at a time: parallel ones got "Too many requests".

The owner asking is the go-ahead for the page you choose. Ask first only when it could sit in
two sections, or would change what a page tells app developers to do.

## 1. Find the page

The tree: `searchConfluence` with
`space = "<space>" AND type IN (page, folder, whiteboard) ORDER BY created ASC` and
`expand: ancestors` (`live_doc` in the CQL is refused), in the space `atlassian.space`
(`<space>`). Find a section or model page there by its title, never by an ID
written here: page IDs are one site's (PT-283). A section's ID is the `id` of the page
with that title in the tree (`title = "<title>"` added to the CQL); the home is the space's
homepage, the tree's root.

| Section | For | Fits when the new info is |
|---|---|---|
| The home page | what the platform gives and asks, components | a new component or promise |
| Tutorials | learning by doing: "Your first app: from app-template to prod" | a step or shortcut in creating an app |
| How-to guides | one job each, for an app that runs | a task an app developer does |
| Reference | the app contract, chart, workflows, `platform.lock`, environments | a value, input, pin or name |
| Explanation | why it works this way | a design reason or a comparison |
| Platform team | the team's decisions and incidents | internal, not for app developers |

Prefer an existing page (search `text ~ "<key word>"` in the space). A new page only for a
new job, a new thing to look up, or a new why; the section's Child pages macro lists it.

## 2. Write it in the page's style

Read the target in full as HTML (`getConfluenceContent`, `detail: full`); markdown reads
drop macros, so never write one back. Match it:

- **How-to:** a one-line goal, `**How it works:**`, numbered `## 1. ...` steps with exact
  commands, a "Working example:" link into an app repo, `## If it doesn't work`. Model:
  "Add a secret".
- **Explanation:** "This page explains ...", `## The short version` bullets, links to
  `docs/DESIGN.md` sections. Plans that haven't run are estimates in a note panel, as in
  "Where the platform runs: kind on the laptop, GKE and EKS".
- **Reference:** a short table per topic, each row linking to where the value is defined.
- **Tutorial:** keep the manual steps; a shortcut gets its own section ("Next time: one
  script") with a pointer from the top. Measured times from a real run, dated.

Add only what is new. Link repo files as
`https://github.com/<org>/<repo>/blob/main/<path>`, and every PR and ticket. Never a
secret, token or Keychain entry.

## 3. Publish

1. Before the first write: `executeRead` with `name: getContentFormatGuide`,
   `inputs: {toolName: "updateConfluencePage"}` (or `"createConfluencePage"`).
2. **Edit:** `updateConfluenceContent` with node `edits` (`insertNodeAfter` or
   `replaceNode` on a `localId` from the HTML read), that read's `snapshotToken`, and a
   `versionMessage` naming the change and ticket ("Steps 7 and 9: copy from rust-hello,
   java-hello was removed (PT-104)"). A stale token: read again and redo. A draft
   edit refused with "RangeError from ProseMirror" (a corrupt collab draft, even for a
   whole-body write): read the published page (no `draft`) and redo the edit with its
   `v:<n>` token.
3. **New page:** `createConfluenceContent`, `contentType: page`, an HTML body,
   `parent: {spaceId: "<atlassian.spaceId>", parentContentId: <section id>}`.
   A draft page can't hold attachments (the upload is a 404): publish it before uploading
   its GIFs or images (`createConfluenceAttachment`, then embed each by its `fileId`).
4. **Whiteboard:** a new how-to or explanation page gets one by default (PT-219): its
   "How it works" (or main mechanism) drawn from the real flow in the repo, in the style
   of the whiteboard "Where the platform runs: kind, GKE and EKS infrastructure" (titled
   sections, filled boxes, a colour legend, a footnote). Build the SVG on a fixed grid,
   each box at most 3 short lines, from a JSON spec:
   `scripts/whiteboard.py` (boxes, sections, arrows) or `scripts/flowchart.py` (yes/no
   decisions), examples in `scripts/examples/`. Create it under the page
   (`createConfluenceContent`, `contentType: whiteboard`, the SVG body, after the
   `createConfluenceWhiteboard` format guide). Once made, export it as a PNG
   (`content_format: png`) and look at it (overlaps, clipped text) before embedding: give
   the title `font-scale` and don't start a box with "1." (it imports as a list); write
   "Step 1:". Embed it under that paragraph with the `native-embed:whiteboard` extension:
   copy the `data-type="extension"` div from the HTML of "Where the platform runs: kind on
   the laptop, GKE and EKS" exactly, changing the whiteboard `url` and dropping `macroId`;
   not an `<a ... data-card-appearance="embed">` link. Other pages: offer one.
5. Read the outline back to check the headings landed.

Report the page title and link, new or edited, and what you added in a line. End with
`wrap_up`, the natural follow-up first ("Link it from the home page").
