---
id: TASK-205
title: 'git.commit: executable bit and symlinks'
status: In Progress
assignee: []
created_date: '2026-12-07 16:33'
updated_date: '2026-12-09 03:03'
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
- [x] #1 Verified whether the gap exists
- [x] #2 If it exists: the commit keeps the executable bit and commits a symlink as a symlink, or refuses it with a clear error, with tests
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Read the commit path of git.commit (agent_git). 2. Verify with a test: a commit of an executable file and of a symlink. 3. If a gap exists: keep the mode and the link, or refuse with a clear error; add tests.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Verified 2026-12-09 with two new tests on the old code: (1) a changed executable file of main was committed as 100644, a new executable file too, and a change of the bit only was no change; (2) a symlink of main with a new target gave 'nothing to commit': the commit dropped the change with no error. Plan: keep the executable bit (S_IXUSR of the fstat in the vetted read, as git does); refuse a changed symlink with refused_files (design 5.4: the app commits no symlink).

Fix: repos/tree.read_code_file returns the bytes and S_IXUSR from the fstat of the vetted read; read_link reads a link target with the same O_NOFOLLOW walk. snapshot keeps executable paths, skips a file only when blob and mode match main, and refuses a symlink of main with a new target (reason symlink, refused_files). Git._tree_with, commit_files and tree_with take executable paths (100755); the brain and operator commits keep 100644. git.diff and the viewer diff pass the same set. _with_accepted: bytes come from the accepted view, the mode follows the tree (the guard checks bytes only). Tests: test_git_commit_keeps_the_executable_bit, test_git_commit_refuses_a_changed_symlink_of_main (both red before the fix); 8 test files that touch tree, git and viewer: 297 passed, 1 skipped; test_code_repos.py 32 passed. Follow-up, not fixed: git.restore writes each file with write_file and so drops the executable bit of a 100755 file of the commit.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
git.commit now keeps the executable bit (100755 from S_IXUSR of the vetted read, also for a bit-only change) and refuses a symlink of main with a new target with refused_files. Diff and viewer use the same modes. Design 5.3 and changes/TASK-205.md describe it. Verified by two new tests (red before the fix) and 329 passing tests in the touched files.
<!-- SECTION:FINAL_SUMMARY:END -->
