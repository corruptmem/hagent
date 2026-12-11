---
id: TASK-238
title: 'Machine agents: a higher budget of all machine agents lets waiting work go on'
status: To Do
assignee: []
created_date: '2026-12-11 08:04'
labels:
  - machine
dependencies: []
priority: low
ordinal: 335000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
GET /self gives the daily budget of the agent, but not the state of the budget of all machine agents together. When that budget stopped the default agent and the operator raises it, the agent sees no change. Its waiting items run only on the next budget day, after a change of its own budget or model, or after a restart (found by reading the code in the fix round of TASK-210.23).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After the operator raises the budget of all machine agents, the default agent goes on with its waiting items in less than a minute (test)
<!-- AC:END -->
