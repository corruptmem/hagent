---
id: TASK-201
title: Remove the vacuous protected-file commit test and fix design 11.4
status: To Do
assignee: []
created_date: '2026-12-07 16:33'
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
- [ ] #1 The test is removed or rewritten to test the guard of design 7.3
- [ ] #2 Design 11.4 matches design 7.3
<!-- AC:END -->
