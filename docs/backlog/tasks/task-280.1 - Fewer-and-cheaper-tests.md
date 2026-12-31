---
id: TASK-280.1
title: Fewer and cheaper tests
status: In Progress
assignee: []
created_date: '2026-12-31 16:46'
updated_date: '2026-12-31 19:01'
labels: []
dependencies: []
parent_task_id: TASK-280
priority: high
ordinal: 561000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The repository has 199,000 lines of tests for 189,000 lines of code, and the full check costs 5,100 to 5,500 CPU seconds. The user said on 2026-12-31 that we write too many tests and clean up too little. This replaces criterion 4 of TASK-280 (same number of tests).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The full check costs at most 2,600 CPU seconds, half of today
- [ ] #2 At least 35 percent of the lines of the tests are gone
- [ ] #3 The tests that guard approval, scope, secrets, budget, lost data, migrations of real data and the link protocol stay, each rule one time and not in five copies. A list names each deleted group and what covers it now
- [ ] #4 Faults put into the code on purpose in the guarded areas are still caught
- [ ] #5 AGENTS.md has short rules: when a change needs a test, what gets none, the time that a test may cost, and that helpers run only the test files of their change
- [ ] #6 The full check fails when the lines of the tests go above a stored bound by more than 10 percent, so that growth is a decision. It prints the CPU time and never fails on it
<!-- AC:END -->
