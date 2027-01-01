---
id: TASK-326
title: 'Prepare the live update: rehearsal with a copy of the live data'
status: In Progress
assignee: []
created_date: '2027-01-01 21:57'
updated_date: '2027-01-01 22:47'
labels:
  - release
dependencies: []
priority: high
ordinal: 588000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The live server runs 817e7df4. Main has 576 commits and 40 migrations more. Before the operator decides on the update, prove it with a copy of the live data and the live machines in an isolated VM. No change of the live system.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The update of a copy of the live data and both live machines works in an isolated VM, with the time that the app is off
- [ ] #2 The way back to the live version works with the same data, and the time is known
- [x] #3 The full playground test passes on main
- [x] #4 Each live agent program is checked against the new app: model calls, error output, message numbers, memory limit, removed routes
- [ ] #5 A written procedure names each command for the day, the checks after it and the point of no return
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All 45 playground tests pass (44 and 1 in two runs side by side) after a correction of the scripted model (699632fb); no product fault. The two live agent programs: no break found by reading and 8 offline tests. Private report outside the repository.
<!-- SECTION:NOTES:END -->
