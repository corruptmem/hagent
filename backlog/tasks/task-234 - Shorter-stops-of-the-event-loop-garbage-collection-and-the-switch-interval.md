---
id: TASK-234
title: 'Shorter stops of the event loop: garbage collection and the switch interval'
status: To Do
assignee: []
created_date: '2026-12-10 20:31'
labels:
  - performance
dependencies: []
priority: low
ordinal: 328000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Found in TASK-210.35. A full garbage collection of the app stops the event loop for 70 to 123 ms when many objects are alive. It caused a delay of 129 ms in one probe with HA calls of 99,000 values. gc.freeze() after the start lowered the delay of such a row from 78 to 41 ms in a first test. The switch interval of Python (5 ms) causes a part of the delay of threads that parse: sys.setswitchinterval(0.001) lowered JSON traces from 47-57 ms to 19-32 ms. Both settings change the full app and each harness, so they need their own measurement. The probes are attached to TASK-210.35 notes by name only.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A measurement shows the longest delay, the memory and the CPU time with and without each setting, with the number of objects of a real install
- [ ] #2 Each setting that the app uses has a comment with its measured reason, and the others are not in the code
<!-- AC:END -->
