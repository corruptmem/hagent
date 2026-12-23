---
id: TASK-264.3
title: 'hagent-default-template: a local test UI for the agent'
status: To Do
assignee: []
created_date: '2026-12-23 03:55'
labels:
  - machine
dependencies: []
parent_task_id: TASK-264
ordinal: 405000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants to play with the agent on a workstation, as a part of a development and evaluation loop: change the prompt, a tool or the model, send messages, look at each step, and compare. It runs with no hagent, no machine and no Home Assistant. It lives in the repository and never reaches the published image. Agree the scope with the operator before the build.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 One command starts the UI on a workstation with the real agent code
- [ ] #2 The published image holds no file and no package of the UI
<!-- AC:END -->
