---
id: TASK-292.22
title: 'Machines: a repair loop for a failed stop, delete or limit change'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 16:20'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 494000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app applies the wanted state of a machine at one event and at the app start only. A stop, a delete or a lower limit that fails once stays undone.

Source: code review of 2026-12-30, findings F23, F24. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 After a stop that failed once, the machine of an agent that is off is stopped within 2 minutes with no app restart.
- [ ] #2 After a delete that failed once, the machine is removed within 2 minutes.
- [ ] #3 The status of the agent shows the failed step and its error until the repair.
- [ ] #4 After an app restart with a lower setting, the Incus config of an existing machine has the lower limits.
- [ ] #5 A limits patch that failed applies at the next converge.
- [ ] #6 `GET /self` never shows a limit that the Incus config does not have.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
