---
id: TASK-66.13.1
title: Read-only repository viewer for code agents
status: To Do
assignee: []
created_date: '2026-11-29 13:13'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66.13
priority: high
ordinal: 101000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator cannot see the code of a code agent. The repository is in the private /data of the app, and no route or screen shows it. Add read-only management routes and a UI view: the file tree of the working tree, the content of one file (text, with a size cap; binary files shown as binary), the commit log (paged), one commit with its diff, and the dirty files with their diff against HEAD. Use the hardened git runner of TASK-66.2. Never follow symlinks out of the tree. Do not depend on TASK-66.9 or TASK-66.10. Read frontend/README.md first. Update docs/api.md.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The operator can browse the files of a code agent and read a file in the UI
- [ ] #2 The operator can read the commit log, one commit with its diff, and the uncommitted changes
- [ ] #3 A path outside the tree, a symlink out of the tree and a .git path are refused, and tests prove it
- [ ] #4 The routes refuse agents that are not of the kind code, and with code_agents off no behaviour changes, and a test proves it
<!-- AC:END -->
