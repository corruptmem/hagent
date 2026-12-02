---
id: TASK-102
title: Flaky test_cancelled_turn_clears_and_ignores_later_accept under parallel load
status: In Progress
assignee: []
created_date: '2026-12-02 00:36'
updated_date: '2026-12-02 15:32'
labels: []
dependencies: []
priority: low
type: bug
ordinal: 145000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
test_approvals.py::test_cancelled_turn_clears_and_ignores_later_accept failed once in a full parallel check (notify_calls empty, expected 1) and passed in the rerun and 5 runs of the file. Probably a wall-time wait that is too short under load.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The test waits on the event, not on wall time, and passes in 20 parallel full runs
<!-- AC:END -->
