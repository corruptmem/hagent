---
id: TASK-292.12
title: 'An agent that is off gets no HA, model or stream access at once'
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 484000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The access must end at the off switch, not at the stop of the machine.

Source: code review of 2026-12-30, finding F13. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After the off switch, an HA service call and a model call on the channel get an error, and HA and the provider get nothing, also while the machine still runs.
- [ ] #2 The open HA WebSockets and radio streams of the agent end at the off switch.
<!-- AC:END -->
