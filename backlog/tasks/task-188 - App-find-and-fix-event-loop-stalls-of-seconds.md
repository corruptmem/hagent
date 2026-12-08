---
id: TASK-188
title: 'App: find and fix event-loop stalls of seconds'
status: In Progress
assignee: []
created_date: '2026-12-07 02:03'
updated_date: '2026-12-08 17:28'
labels:
  - performance
  - app
  - observing
dependencies: []
ordinal: 231000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app main loop stalls for seconds (2 s on 2026-12-07 01:09, 13.6 s on 2026-12-06 17:35); every request and HA call waits, so the UI shows Loading and code worker calls time out. The app runs on a GIL build of Python 3.14, so CPU work in worker threads (Pydantic validation of whole conversation snapshots of about 1 MB, snapshot saves, compaction) can hold the loop. The TASK-180 watchdog records stall stacks. TASK-185 measured the cold transcript parse at 6 to 60 ms idle and up to 662 ms under load.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The thread and the code that hold the loop in the recorded long stalls are named, from watchdog stacks
- [ ] #2 That work moves off the GIL path (process pool, smaller parse, or a cache filled at turn end) or is split into short pieces
- [ ] #3 Under a realistic load test no loop stall is above 250 ms; the watchdog shows no stall above 2 s for 24 h live
- [ ] #4 Tests cover the change
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: 21.7 h on 0.5.65 with no stall above 2 s; max lag 0.94 s. AC3 (no stall above 250 ms under load) is not proven.

2026-12-08 backlog review: In Progress, label observing. The watchdog (TASK-180) records the stack of each stall above 2 s. AC1 waits for a recorded long stall.
<!-- SECTION:NOTES:END -->
