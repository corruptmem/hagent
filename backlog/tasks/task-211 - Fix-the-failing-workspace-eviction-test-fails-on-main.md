---
id: TASK-211
title: Fix the failing workspace eviction test (fails on main)
status: To Do
assignee: []
created_date: '2026-12-08 20:56'
labels:
  - tests
dependencies: []
priority: medium
ordinal: 269000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
tests/test_workspace_eviction.py::test_output_file_result_lists_evicted_files fails on main 5e4f4cfb with WorkspaceError 'Eviction could not free enough space' (workspace/files.py:801). Found by the TASK-208.1 builder and reviewer. Find out if it depends on the host disk state and make it deterministic.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The test passes on a clean main and does not depend on the free space of the host disk
<!-- AC:END -->
