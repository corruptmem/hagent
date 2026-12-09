---
id: TASK-218
title: Guard write-back keeps the executable bit
status: In Progress
assignee: []
created_date: '2026-12-09 06:35'
updated_date: '2026-12-09 07:58'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. guard_service._restore: keep the executable bit when it writes the accepted bytes back: the bit of the tree file (read_code_file), else the mode of main (Git.main_executable, now public).
2. restore() and write_file get executable.
3. Test: a rejected byte change and a rejected deletion of an executable AGENTS.md keep mode 0700 in the tree and 100755 in the next commit.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built: guard_service._restore takes the executable bit of the tree file (read_code_file, the same fstat as the tree rules), or of main (Git.main_executable, now public) when the tree has no such file, and passes it to restore() and write_file. The guard still checks bytes only (design-code-first 7.3). Test test_code_guard.py::test_a_rejected_change_keeps_the_executable_bit[False/True]: a rejected byte change and a rejected deletion of an executable AGENTS.md keep mode 0700 in the tree and 100755 in the next commit. Both cases fail with executable=False in _restore (tree mode 0600).
<!-- SECTION:NOTES:END -->
