# This repo's part of /platform-wiki

`/platform-wiki` is generic; this file holds what only this platform's space needs. The
skill loads it after `platform.yaml`.

## The space

For app developers, sorted by what the reader is trying to do (Diátaxis). Ask first when a
change would alter what a page tells app developers to do.

| Section | For | Fits when the new info is |
|---|---|---|
| The home page | what the platform gives and asks, components | a new component or promise |
| Tutorials | learning by doing: "Your first app: from app-template to prod" | a step or shortcut in creating an app |
| How-to guides | one job each, for an app that runs | a task an app developer does |
| Reference | the app contract, chart, workflows, `platform.lock`, environments | a value, input, pin or name |
| Explanation | why it works this way | a design reason or a comparison |
| Platform team | the team's decisions and incidents | internal, not for app developers |

## Model pages

- **How-to:** "Add a secret". A "Working example:" links into an app repo.
- **Explanation:** links to `docs/DESIGN.md` sections; plans that haven't run are
  estimates in a note panel, as in "Where the platform runs: kind on the laptop, GKE and
  EKS".
- **Whiteboard style:** "Where the platform runs: kind, GKE and EKS infrastructure". Copy
  the embed from the HTML of "Where the platform runs: kind on the laptop, GKE and EKS".
- A `versionMessage` example: "Steps 7 and 9: copy from rust-hello, java-hello was removed".
