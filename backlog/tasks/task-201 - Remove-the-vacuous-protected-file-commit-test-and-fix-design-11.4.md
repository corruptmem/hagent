---
id: TASK-201
title: Remove the vacuous protected-file commit test and fix design 11.4
status: In Progress
assignee: []
created_date: '2026-12-07 16:33'
updated_date: '2026-12-09 02:49'
labels: []
dependencies: []
priority: low
ordinal: 244000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
test_git_commit_refuses_a_changed_protected_file loops over PROTECTED_PATHS, which is empty since TASK-109, so it asserts nothing. Design 11.4 still says each layer refuses core.toml, OPERATOR.md and env, which contradicts design 7.3. Found in the TASK-66.8 audit.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The test is removed or rewritten to test the guard of design 7.3
- [x] #2 Design 11.4 matches design 7.3
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Find the vacuous test and the PROTECTED_PATHS constant. 2. Remove the test, or rewrite it against the guard of design 7.3. 3. Make design 11.4 match design 7.3.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Removed test_git_commit_refuses_a_changed_protected_file: PROTECTED_PATHS is empty, and test_code_guard.py already tests the guard of design 7.3 at commit time (test_the_commit_holds_the_accepted_bytes_of_a_guarded_path). Rewrote the protected-files bullet of design 11.4 to state the guarded paths and the guard of 7.3. Finding, not fixed: PROTECTED_PATHS and PROTECTED_TOPS are still read in repo_workspace, repo_tools, runtime, oneoff and test_runs, but they are always empty; a later cleanup can remove them. test_code_turn_tools.py: 64 passed, 1 skipped.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Removed the vacuous protected-file commit test (the guard tests of test_code_guard.py cover design 7.3). Design 11.4 now matches design 7.3. Verified: test_code_turn_tools.py passes, ruff and mypy clean.
<!-- SECTION:FINAL_SUMMARY:END -->
