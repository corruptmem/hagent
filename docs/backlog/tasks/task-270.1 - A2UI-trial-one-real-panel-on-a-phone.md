---
id: TASK-270.1
title: 'A2UI trial: one real panel on a phone'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-25 21:45'
updated_date: '2027-01-01 01:49'
labels:
  - web
dependencies:
  - TASK-264.2
documentation:
  - docs/decisions/2026-12-25-show-agent-panels-in-the-chat-with-a2ui.md
parent_task_id: TASK-270
priority: medium
type: feature
ordinal: 435000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Before the full build, prove that A2UI fits. The React renderer (@a2ui/react) has no 1.0 release, and its zod peer version can conflict with the UI. The trial gives the operator one real panel to try. No live deployment without the operator.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The report says if the renderer draws A2UI 1.0 panels in the style of the UI, and what it adds to the bundle size
- [x] #2 The report says how a simple chart works in the catalog
- [x] #3 Panel data cannot run code, load a remote file or open a link without a check; a test shows each case
- [ ] #4 The operator tried one panel on a phone and accepts the result
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-29: the trial is on the branch feat/task-270-1-a2ui-trial (a220b0b5) on the build server; it does not land. Result: A2UI 1.0 works with our own React catalog, loaded only when a chat has a panel: 121 kB gzip, main script +0.14 kB. The stock catalog does not fit our style. A chart is an own component with inline SVG. Three hostile reviews: small panels could freeze the page, skip the link check, send 10 MB and imitate an approval card. All are fixed in the trial. The report lists the conditions for TASK-270.2 and 270.3; the app must check the limits itself. Risks: releases with breaking changes, and zod 3 with advisory GHSA-mrhx-c7xc-m3w5. Open: the operator tries a panel on a phone.

2026-12-29: the operator agreed to a trial on the tailnet. The build server serves the harness of the branch with fake data; no live hagent is behind it. Remove the serve rule after the trial.

2027-01-01: the operator skips the separate phone trial. The operator tries the panels on the shared playground after the build.
<!-- SECTION:NOTES:END -->
