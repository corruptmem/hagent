---
id: TASK-210.3
title: 'Machine harness: outer shell, machine lifecycle and the channel server'
status: To Do
assignee: []
created_date: '2026-12-08 18:06'
labels:
  - machine
dependencies:
  - TASK-210.1
  - TASK-210.2
  - TASK-208.1
documentation:
  - >-
    docs/decisions/2026-12-08-add-a-sandbox-harness-with-a-minimal-outer-shell.md
parent_task_id: TASK-210
type: feature
ordinal: 263000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Implement the machine harness behind the harness interface: provision, start, stop and remove a machine on the chosen runtime; bind the channel socket and /bin/hagent; memory, CPU and disk limits; no direct network. The channel server routes paths to the surface.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The harness passes the harness interface tests and runs a machine with the default image
- [ ] #2 No app data, key or token is visible inside the machine (test)
- [ ] #3 Limits stop a runaway machine without effect on the app (test)
<!-- AC:END -->
