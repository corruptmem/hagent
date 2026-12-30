---
id: TASK-292.26
title: 'Default agent: read an invocation while the hold is full'
status: To Do
assignee: []
created_date: '2026-12-30 04:48'
labels:
  - review
  - default-template
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 498000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
With 8 held chat items, the default agent stops its reads. An invocation then ends at its deadline.

Source: code review of 2026-12-30, finding F29. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With 20 waiting chat items behind a long turn, an invocation gets its result within its deadline.
- [ ] #2 `_unpark` never puts more than the limit into the hold.
<!-- AC:END -->
