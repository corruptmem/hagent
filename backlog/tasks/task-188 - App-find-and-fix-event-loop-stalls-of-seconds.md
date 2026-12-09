---
id: TASK-188
title: 'App: find and fix event-loop stalls of seconds'
status: In Progress
assignee: []
created_date: '2026-12-07 02:03'
updated_date: '2026-12-09 08:51'
labels:
  - performance
  - app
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

Live evidence 2026-12-09 (live 0.5.65, up since 2026-12-07): 3 loop stalls overnight, 2.8 s (02:44 UTC), 3.5 s (03:25) and 37.5 s (03:41). Each stack is the same: apscheduler AsyncIOScheduler wakeup -> _process_jobs -> SQLAlchemyJobStore.update_job -> engine.begin() commit -> sqlite3 commit, on the event loop. The scheduler job store writes synchronously in the loop; a slow SQLite commit (WAL checkpoint, fsync, disk contention on the HA host) blocks the whole app. Fix direction: move the job store off the loop (a MemoryJobStore with our own persistence of next-run times through the async database, or run the APScheduler jobstore writes in a thread), and check other synchronous SQLite commits on the loop. The operator saw the old hagent UI not load around 07:58 UTC (it came back by itself).

2026-12-09 08:20-08:31 UTC live: every DB-backed API route (agents list, agent get, memory diagnostics) timed out after 30 s while the loop stayed healthy and non-DB routes answered: the single sqlite worker thread (storage/database.py, ThreadPoolExecutor max_workers=1) was saturated. HA host I/O pressure 'some' 18-30% sustained. Stopping the hagent app dropped it to 0.03% within 90 s, so the hagent database load saturates the host disk. Likely: large live tables (no retention deployed) plus one audit row per code tool call, each commit with fsync. The operator stopped the app at 08:29 (lead did it on request).

2026-12-09 08:30-08:49: root cause of the I/O saturation and the UI timeouts: hagent.db was 12 GB, 9.2 GB of it pipeline turns of two deleted agents. Removed by hand and VACUUMed to 2.3 GB; after the start, HA host I/O pressure under 1%, /api/agents answers at once. Follow-up TASK-219 makes the cleanup automatic.
<!-- SECTION:NOTES:END -->
