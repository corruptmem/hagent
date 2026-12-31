---
id: TASK-280.3
title: Shorten the slow git tests
status: In Progress
assignee: []
created_date: '2026-12-31 22:29'
updated_date: '2026-12-31 22:30'
labels:
  - tooling
  - tests
dependencies: []
parent_task_id: TASK-280
priority: high
type: enhancement
ordinal: 567000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Two files, `test_outside_git.py` and `test_machine_origin.py`, hold 65 of the 4,979 app tests. They took 27 percent of the summed test time in a run on kraken on 2026-12-31 (630 of 2,292 s). The longest test, `test_the_remote_changes_at_each_place[main]`, took 63 s. One test runs in one worker, so the longest test sets the lowest possible time of the suite.

The run used 12 workers at low priority on a loaded host, and a landing ran at the same time. The same test took 6 s alone. So the share is more reliable than the times. Measure again before the change.

These tests guard the git origin of a machine and the push of an outside program. A fault there can lose data. Keep each rule covered.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 No app test takes more than 10 s in a full run on a quiet build server, or the task records the reason for each exception
- [ ] #2 Each rule that the two files guard still has a test; faults put into the code on purpose show it
- [ ] #3 If a long variant leaves the normal check, a named command and a defined time or trigger run it
- [ ] #4 The summed time of the two files is measured before and after
<!-- AC:END -->
