---
id: TASK-210.42
title: 'Machine approval card: Undo of a decision'
status: To Do
assignee: []
created_date: '2026-12-11 21:01'
labels:
  - machine
dependencies:
  - TASK-210.28
parent_task_id: TASK-210
ordinal: 342000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part B), board MachineAgentCode. A decided approval card shows its result line and an Undo button. An undo of a grant writes a new definition version that takes the scope back. An undo of a denial opens the request again if it has not expired.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Undo of a grant takes the scope back through a new definition version (test)
- [ ] #2 Undo of a denial opens the request again before its expiry, and is refused after (test)
<!-- AC:END -->
