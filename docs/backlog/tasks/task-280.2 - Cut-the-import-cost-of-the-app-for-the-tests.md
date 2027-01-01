---
id: TASK-280.2
title: Choose the number of test workers after the import is smaller
status: In Progress
assignee: []
created_date: '2026-12-31 22:29'
updated_date: '2027-01-01 00:31'
labels:
  - tooling
  - tests
  - observing
dependencies:
  - TASK-305
  - TASK-280.3
parent_task_id: TASK-280
priority: high
type: enhancement
ordinal: 566000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app test suite does not use the build server well. A run on kraken on 2026-12-31 with 12 workers took 271 s and used 1,444 CPU seconds. So it kept about 5 of the 40 CPUs busy. The run had a low priority, the load was 52 to 127, and a landing ran at the same time. Thus the times are high.

More workers gave little until now, because each worker pays about 18 CPU seconds to load the suite before its first test. A run of one small file needs about 8 s for tests of 0.5 s, for the same reason. TASK-305 removes the unused chat-model path, which is most of the import. TASK-280.3 shortens the longest tests, which set the lowest possible time.

After both, measure the start again, remove the largest cost that is left, and choose the worker count from measurements. Kraken sets HAGENT_TEST_WORKERS=16. The default in mise.toml is 8.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The CPU time of the app import, of one small test file and of the load of the suite in one worker is measured after TASK-305; the goal is a start of 3 s or less for one file
- [ ] #2 The app suite is measured with 16, 24 and 32 workers on a quiet build server, with wall time, CPU time and peak memory
- [x] #3 The worker count on kraken follows from these runs, and the default stays safe on a small host
- [x] #4 docs/tooling.md gives the new times and the reason for the count
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2027-01-01: on main as 7960c036 and 2a26233f. One small test file takes 2.6 s (3.8 s before this task, 8.6 s before TASK-305). 16 workers on kraken and the default 8 stay: 24 and 32 gave no proven gain. Criterion 2 is open: the server was never quiet, the lowest load in 38 minutes was 28. The last landing took 165 s for the full check at a load of 66, and 2,929 CPU s.
<!-- SECTION:NOTES:END -->
