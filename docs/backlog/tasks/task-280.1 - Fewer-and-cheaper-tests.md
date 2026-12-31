---
id: TASK-280.1
title: Fewer and cheaper tests
status: In Progress
assignee: []
created_date: '2026-12-31 16:46'
updated_date: '2026-12-31 21:29'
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
- [x] #2 At least 35 percent of the lines of the tests are gone
- [x] #3 The tests that guard approval, scope, secrets, budget, lost data, migrations of real data and the link protocol stay, each rule one time and not in five copies. A list names each deleted group and what covers it now
- [x] #4 Faults put into the code on purpose in the guarded areas are still caught
- [x] #5 AGENTS.md has short rules: when a change needs a test, what gets none, the time that a test may cost, and that helpers run only the test files of their change
- [x] #6 The full check fails when the lines of the tests go above a stored bound by more than 10 percent, so that growth is a decision. It prints the CPU time and never fails on it
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-31: on main as e5fb4ae5, 73639a41 and 4f1c7312. Test lines 205,058 before, 128,821 now (37 percent less). The first cut removed too much: 10 of 13 checked access and data rules had no other test. A run of planted faults followed, and 76 small tests came back. Smaller gaps stay open by decision, for example some undo cases and a doubled message after a failed delivery. Criterion 1 is open: 2,507 CPU s in a measured run, 3,090 CPU s in the last landing on a loaded computer. The wall time is about 4 minutes.
<!-- SECTION:NOTES:END -->
