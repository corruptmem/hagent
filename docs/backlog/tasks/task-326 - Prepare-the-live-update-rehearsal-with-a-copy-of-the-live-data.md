---
id: TASK-326
title: 'Prepare the live update: rehearsal with a copy of the live data'
status: Done
assignee: []
created_date: '2027-01-01 21:57'
updated_date: '2027-01-02 03:30'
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
- [x] #1 The update of a copy of the live data and both live machines works in an isolated VM, with the time that the app is off
- [x] #2 The way back to the live version works with the same data, and the time is known
- [x] #3 The full playground test passes on main
- [x] #4 Each live agent program is checked against the new app: model calls, error output, message numbers, memory limit, removed routes
- [x] #5 A written procedure names each command for the day, the checks after it and the point of no return
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All 45 playground tests pass (44 and 1 in two runs side by side) after a correction of the scripted model (699632fb); no product fault. The two live agent programs: no break found by reading and 8 offline tests. Private report outside the repository.

The live update ran on 2027-01-02 with the yes of the operator: app dd373bbf since 03:22 UTC (102 s down), HA integration of the same commit since 03:27 UTC. No denied call, no missing entity, heating and both agents work.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Rehearsed in an isolated VM with a copy of the live data and both live machines: the update works three times, one of them with a power cut in the migration. App down 37 to 59 s, 40 migrations in about 5 s, no row, file or entity lost. The way back works (app down 32 to 38 s) and needs a cover of the boiler. The guide now writes its files to the disk with sync and keeps the drop-in files (e5df78ac). All 45 playground tests pass. The procedure for the day is outside the repository. Not checked: a real model, a real boiler, MQTT, push, the UI in a browser. The live update itself needs the yes of the operator.
<!-- SECTION:FINAL_SUMMARY:END -->
