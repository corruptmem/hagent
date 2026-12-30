---
id: TASK-292.25
title: 'Integration: apply the hello before the entities become available'
status: To Do
assignee: []
created_date: '2026-12-30 04:48'
labels:
  - review
  - integration
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 497000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
At each reconnect, each entity first writes its old value as a live state. A state trigger can fire on it.

Source: code review of 2026-12-30, finding F28. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After a reconnect, no entity writes a state from before the drop (a test records the `state_changed` events).
<!-- AC:END -->
