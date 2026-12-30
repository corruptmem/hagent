---
id: TASK-292.7
title: 'Scope check: bound the work for one service call'
status: To Do
assignee: []
created_date: '2026-12-30 04:46'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 479000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The scope check of a very large service call runs too long on the event loop.

Source: code review of 2026-12-30, finding F8. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A service call with data above a size bound is refused in less than 50 ms of event-loop time.
- [ ] #2 A test measures the longest event-loop stop during the largest service call that the channel accepts.
- [ ] #3 A service call with normal data behaves as before.
<!-- AC:END -->
