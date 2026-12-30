---
id: TASK-292.28
title: 'Version export: a time limit, a byte limit and a stop when the browser leaves'
status: To Do
assignee: []
created_date: '2026-12-30 04:48'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 500000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The export runs in the app process with no bound.

Source: code review of 2026-12-30, finding F32. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The match of a backup exclusion has a bounded time for each accepted pattern and path.
- [ ] #2 The export ends within 5 s after the browser leaves.
- [ ] #3 An export above the byte limit or the time limit ends with an error.
- [ ] #4 The export never stops the event loop for more than 50 ms.
<!-- AC:END -->
