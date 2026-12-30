---
id: TASK-292.34
title: >-
  Machines: finish a cut revert, start the channels first, and end a stuck
  terminal
status: To Do
assignee: []
created_date: '2026-12-30 04:49'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 506000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Three low findings in the life of a machine.

Source: code review of 2026-12-30, findings F54, F55, F56. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After an app stop in the middle of a revert, the next start finishes the revert and sends the wake to the agent.
- [ ] #2 At the app start, one slow machine does not delay the channels of the other agents: they answer within 5 s.
- [ ] #3 A terminal whose input waits 10 s ends, and its slot is free.
<!-- AC:END -->
