---
id: TASK-255.3
title: 'App: remove the pipeline harness'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-18 22:22'
updated_date: '2026-12-18 22:27'
labels:
  - machine
  - app
  - cleanup
dependencies: []
parent_task_id: TASK-255
ordinal: 381000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove the pipeline harness: pipeline/, the rule engine and backtests, sub-agents, forks, the manage tools of pipelines and the pipeline guardrails, with their routes, settings, frontend screens and tests. A new migration drops the pipeline tables. A database with pipeline agents still loads: the app reports such an agent as unsupported and does not crash.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No module, route, setting or screen of the pipeline harness remains
- [ ] #2 A new timestamp migration drops the pipeline tables; old migrations stay
- [ ] #3 A test proves that a stored agent of a removed kind does not stop the app start
- [ ] #4 The touched tests, ruff and mypy pass
<!-- AC:END -->
