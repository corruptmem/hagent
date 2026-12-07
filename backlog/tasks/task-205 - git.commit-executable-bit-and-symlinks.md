---
id: TASK-205
title: 'git.commit: executable bit and symlinks'
status: To Do
assignee: []
created_date: '2026-12-07 16:33'
labels: []
dependencies: []
priority: low
ordinal: 248000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent commit may store every file as mode 100644 and may not commit a changed symlink as a symlink (TASK-66.8.4 follow-up, not verified in the TASK-66.8 audit). Verify first.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Verified whether the gap exists
- [ ] #2 If it exists: the commit keeps the executable bit and commits a symlink as a symlink, or refuses it with a clear error, with tests
<!-- AC:END -->
