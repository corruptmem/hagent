---
id: TASK-292.20
title: >-
  One stored definition that does not load must not stop the agent list or the
  app start
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 492000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The store validates all definitions together, so one bad row stops all of them. A stricter rule in a later release has the same effect.

Source: code review of 2026-12-30, finding F21. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A definition with a number that is not finite is refused with HTTP 400.
- [ ] #2 A save whose stored text does not load again is rolled back.
- [ ] #3 With one stored definition that does not load, the app starts, the list shows the other agents, and the operator can delete or restore the bad one.
<!-- AC:END -->
