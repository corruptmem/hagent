---
id: TASK-270.1
title: 'A2UI trial: one real panel on a phone'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-25 21:45'
updated_date: '2026-12-29 03:56'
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
- [ ] #1 The report says if the renderer draws A2UI 1.0 panels in the style of the UI, and what it adds to the bundle size
- [ ] #2 The report says how a simple chart works in the catalog
- [ ] #3 Panel data cannot run code, load a remote file or open a link without a check; a test shows each case
- [ ] #4 The operator tried one panel on a phone and accepts the result
<!-- AC:END -->
