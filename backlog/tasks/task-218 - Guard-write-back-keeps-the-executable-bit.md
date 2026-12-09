---
id: TASK-218
title: Guard write-back keeps the executable bit
status: To Do
assignee: []
created_date: '2026-12-09 06:35'
labels:
  - code-agents
dependencies: []
priority: low
ordinal: 279000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the batch 3 review (S1): code/guard_service.py writes the accepted bytes of a rejected change of a guarded file back with write_file and no executable flag, so the tree gets mode 0600 and the next commit stores 100644 for a file that main holds as 100755.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A rejected change of an executable guarded file keeps mode 100755 in the tree and in the next commit (test)
<!-- AC:END -->
