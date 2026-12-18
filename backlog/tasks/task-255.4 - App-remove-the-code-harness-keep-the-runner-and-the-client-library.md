---
id: TASK-255.4
title: 'App: remove the code harness, keep the runner and the client library'
status: To Do
assignee: []
created_date: '2026-12-18 22:22'
updated_date: '2026-12-18 22:23'
labels:
  - machine
  - app
  - cleanup
dependencies:
  - TASK-255.3
parent_task_id: TASK-255
ordinal: 382000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove the in-app code harness: code/ (worker, conversation turns, goal verifier, trajectory judge, brain storage), the bubblewrap sandbox, workspaces and environments, with their routes, settings, frontend screens (Code tab and code chat) and tests. Keep the client library hagent and its generator: move the generator of the tool modules out of hagent_app.code so that the image build and the runner still get a library. Keep repos/ and github/ where repository push of machine agents (TASK-241.7) uses them. A new migration drops the code tables.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No module, route, setting or screen of the in-app code harness remains
- [ ] #2 The client library builds, and the runner tests pass
- [ ] #3 Repository push of machine agents still works
- [ ] #4 A new timestamp migration drops the code tables; old migrations stay
- [ ] #5 The touched tests, ruff and mypy pass
<!-- AC:END -->
