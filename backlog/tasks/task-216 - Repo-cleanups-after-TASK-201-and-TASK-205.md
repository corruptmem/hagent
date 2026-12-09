---
id: TASK-216
title: Repo cleanups after TASK-201 and TASK-205
status: To Do
assignee: []
created_date: '2026-12-09 04:39'
labels:
  - code-agents
  - chore
dependencies: []
priority: low
ordinal: 276000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From the cleanup batch review: (1) PROTECTED_PATHS and PROTECTED_TOPS are always empty but still read in repo_workspace, repo_tools, runtime, oneoff and test_runs: remove the dead code. (2) git.restore writes each file with mode 0600, so after TASK-205 a restore then commit silently stores 100644 for a 100755 file of main: make restore keep the mode of the tree. (3) The guard checks bytes, not the executable bit: add a test for the mode-only branch of _with_accepted and one sentence in design 7.3. (4) Optional: operator and brain commits pass the mode of main instead of 100644.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No code reads PROTECTED_PATHS or PROTECTED_TOPS
- [ ] #2 git.restore keeps the executable bit of the tree (test)
- [ ] #3 A test covers a mode-only change of a guarded file; design 7.3 states that the guard checks bytes
<!-- AC:END -->
