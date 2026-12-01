---
id: TASK-87
title: Write command file changes back to the working tree
status: To Do
assignee: []
created_date: '2026-12-01 01:10'
labels:
  - code-first
dependencies:
  - TASK-80
priority: high
ordinal: 130000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Commands of run_command run on a throwaway copy of the tree (code/test_runs.py, design-code-first 9.5), so their file changes are lost: ruff format, ruff --fix, code generators and scripts that write results change nothing, and the agent may believe they did. The copy exists because test runs use their own outer UID, and the tree files are 0600 for the worker UID. Fix: after a command ends, write each changed, new or removed file of the copy back to the working tree through the same path as the file tools (repos/tree.py rules: atomic, outer UID of the agent, no symlink or hard link, quota). Never write back protected files, .hagent/ or git-ignored files. When the agent changed the same file through the file tools during the command, keep the file-tool version and report the conflict. A command can opt out (scratch run). The run tree and the live worker are unchanged: they still update only at reload points.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A file that a command changes, creates or removes is changed, created or removed in the working tree after the command; a test runs a formatter-like script and checks the tree
- [ ] #2 Protected files, .hagent/ and git-ignored files are never written back; a test proves each
- [ ] #3 A concurrent file-tool change of the same file wins and the result names the conflict
- [ ] #4 A command run with the opt-out leaves the tree unchanged
- [ ] #5 The run tree and the live worker do not change until the next reload point
<!-- AC:END -->
