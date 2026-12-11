---
id: TASK-210.41
title: >-
  Machine composer: option menu with hints, budget percent, one row on a phone,
  a trace link on each step
status: To Do
assignee: []
created_date: '2026-12-11 21:01'
labels:
  - machine
  - frontend
dependencies: []
parent_task_id: TASK-210
ordinal: 341000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The design audit of 2026-12-11 (part B), board MachineAgentChat. A composer option is a menu button with its label and value ('Model  Fast'); the menu shows each choice with a hint line. The protocol has no hint for a choice today. The budget meter shows a percent and the amount in its tooltip. At 390 px the composer controls take one row. Each step line has a hover link 'Open the trace of this step'.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A harness option choice can carry a hint; the protocol doc, the app check and the UI support it (test)
- [ ] #2 The option control is a menu button with label and value, and the menu shows the hints (test)
- [ ] #3 The budget meter shows a percent; the tooltip has the amount
- [ ] #4 At 390 px the composer controls fit on one row with no overflow (screenshot)
- [ ] #5 Each step has a hover link that opens the trace at its turn (test)
<!-- AC:END -->
