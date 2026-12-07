---
id: TASK-191
title: 'Settings UI: runs_per_turn range matches the model'
status: To Do
assignee: []
created_date: '2026-12-07 02:25'
labels:
  - frontend
  - bug
dependencies: []
priority: low
ordinal: 234000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The Settings UI allows sandbox runs_per_turn 1 to 20, but the model allows 1 to 10000 and the default is 1000 (frontend/src/screens/Settings.tsx).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The UI range and help text match the model range and default
<!-- AC:END -->
