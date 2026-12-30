---
id: TASK-292.5
title: 'Channel: bound the open connections of each agent'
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
ordinal: 477000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The channel counts requests, not connections. One agent must not use the open files of the whole app.

Source: code review of 2026-12-30, finding F6. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The channel of one agent holds at most N connections and closes the next one at once.
- [ ] #2 An idle connection with no request closes after at most 75 s.
- [ ] #3 A test opens 2 N idle connections for one agent, and the channel of another agent still answers.
<!-- AC:END -->
