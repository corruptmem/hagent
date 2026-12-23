---
id: TASK-262
title: 'Repository layout: components/ and docs/'
status: In Progress
assignee:
  - '@builder'
created_date: '2026-12-23 01:46'
updated_date: '2026-12-23 01:58'
labels:
  - cleanup
dependencies: []
priority: high
ordinal: 397000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Operator decision of 2026-12-23. app/ moves to components/hagentd/, integration/ to components/integration/, frontend/ to components/web/. backlog/, spikes/ and changes/ move into docs/. Package names, unit names and paths in the image do not change.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The six folders are at their new places, and git follows the history of the files
- [x] #2 The backlog CLI works with docs/backlog and shows the same tasks
- [x] #3 mise run check passes, with the same number of tests as before
- [x] #4 The build context of the image holds each file that the Dockerfile copies
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Move the six folders with git mv only. 2. Fix each path, the image layout and the Backlog configuration. 3. Compare the test counts, check the build context and run mise run check.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The image is not built: podman is not installed on the build host. A new task ID can collide with an ID on an unmerged branch that has backlog/ at the root, because Backlog.md reads only docs/backlog on other branches.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Commit 1 moves 1577 files with no edit. Commit 2 fixes the paths. mise run check passes: 4512 passed and 69 skipped (4581 collected, as before), integration 155 and 21, machine-agent 377, frontend 755. backlog task list gives the same 375 lines as before. The build context holds each file that the Dockerfile copies.
<!-- SECTION:FINAL_SUMMARY:END -->
