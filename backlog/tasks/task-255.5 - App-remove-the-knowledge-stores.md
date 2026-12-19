---
id: TASK-255.5
title: 'App: remove the knowledge stores'
status: To Do
assignee: []
created_date: '2026-12-18 22:22'
updated_date: '2026-12-18 22:23'
labels:
  - machine
  - app
  - cleanup
dependencies:
  - TASK-255.4
parent_task_id: TASK-255
ordinal: 383000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Machine agents have no knowledge stores. Remove the knowledge package, sqlite-vec, the embedding model settings, the knowledge routes and screens and their tests. A new migration drops the knowledge tables.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No module, route, setting, screen or dependency of the knowledge stores remains
- [ ] #2 A new timestamp migration drops the knowledge tables
- [ ] #3 The touched tests, ruff and mypy pass
<!-- AC:END -->
