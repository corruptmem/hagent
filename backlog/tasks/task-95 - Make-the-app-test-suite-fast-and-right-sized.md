---
id: TASK-95
title: Make the app test suite fast and right-sized
status: In Progress
assignee:
  - '@builder-task95'
created_date: '2026-12-01 20:04'
updated_date: '2026-12-01 20:05'
labels: []
dependencies: []
priority: high
type: chore
ordinal: 138000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app test suite has about 4,200 tests in 140 files (about 76,000 lines, against about 95,000 lines of app source). A full run takes about 10 minutes in one process. Parallel feature branches queue behind it. Goal: a full run in a few minutes, and a suite that has no redundant or low-value tests.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A report (in the task notes) gives the 30 slowest tests and files with --durations, and the cause of each slow group (real sleeps, wall-time waits, subprocess, git, uv, DB setup)
- [ ] #2 A report evaluates the size: duplicated or overlapping tests, over-parametrised cases, tests that only repeat another test, tests of removed features; with a count and a recommendation per group
- [ ] #3 No test is deleted without the lead's approval of the list in the report
- [ ] #4 The suite runs in parallel (pytest-xdist or equivalent) where safe, with per-worker temp folders and no shared state; mise run check uses it
- [ ] #5 Slow fixtures and real sleeps are fixed where a fake clock or shared fixture works
- [ ] #6 The full app suite time before and after is in the notes
<!-- AC:END -->
