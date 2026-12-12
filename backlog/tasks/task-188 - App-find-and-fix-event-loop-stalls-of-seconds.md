---
id: TASK-188
title: 'App: find and fix event-loop stalls of seconds'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 02:03'
updated_date: '2026-12-12 09:27'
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

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Replace the SQLAlchemyJobStore of the scheduler with a write-behind job store: the scheduler reads and writes an in-memory MemoryJobStore; one writer thread applies each add, update and remove to the same SQLite table (jobs.sqlite, same format). The start loads the table in a thread. The stop flushes the writer in a thread.
2. Keep missed runs, coalescing, misfire grace and restart behaviour; test them with the new store (restart reads the file).
3. Test: a patched commit that sleeps 2 s; the loop lag stays under 0.2 s while the scheduler fires jobs.
4. Search for other blocking calls on the loop (sync SQLite, file writes, git, large JSON) and fix or record them.
5. Diagnostics: the writer thread logs slow commits with their cause; the watchdog names the cause of a stall.
6. Docs (design.md scheduler section), changelog fragment changes/TASK-188.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-08 backlog review: 21.7 h on 0.5.65 with no stall above 2 s; max lag 0.94 s. AC3 (no stall above 250 ms under load) is not proven.

2026-12-08 backlog review: In Progress, label observing. The watchdog (TASK-180) records the stack of each stall above 2 s. AC1 waits for a recorded long stall.

Live evidence 2026-12-09 (live 0.5.65, up since 2026-12-07): 3 loop stalls overnight, 2.8 s (02:44 UTC), 3.5 s (03:25) and 37.5 s (03:41). Each stack is the same: apscheduler AsyncIOScheduler wakeup -> _process_jobs -> SQLAlchemyJobStore.update_job -> engine.begin() commit -> sqlite3 commit, on the event loop. The scheduler job store writes synchronously in the loop; a slow SQLite commit (WAL checkpoint, fsync, disk contention on the HA host) blocks the whole app. Fix direction: move the job store off the loop (a MemoryJobStore with our own persistence of next-run times through the async database, or run the APScheduler jobstore writes in a thread), and check other synchronous SQLite commits on the loop. The operator saw the old hagent UI not load around 07:58 UTC (it came back by itself).

2026-12-09 08:20-08:31 UTC live: every DB-backed API route (agents list, agent get, memory diagnostics) timed out after 30 s while the loop stayed healthy and non-DB routes answered: the single sqlite worker thread (storage/database.py, ThreadPoolExecutor max_workers=1) was saturated. HA host I/O pressure 'some' 18-30% sustained. Stopping the hagent app dropped it to 0.03% within 90 s, so the hagent database load saturates the host disk. Likely: large live tables (no retention deployed) plus one audit row per code tool call, each commit with fsync. The operator stopped the app at 08:29 (lead did it on request).

2026-12-09 08:30-08:49: root cause of the I/O saturation and the UI timeouts: hagent.db was 12 GB, 9.2 GB of it pipeline turns of two deleted agents. Removed by hand and VACUUMed to 2.3 GB; after the start, HA host I/O pressure under 1%, /api/agents answers at once. Follow-up TASK-219 makes the cleanup automatic.

2026-12-09 fix (branch loop-stalls): new scheduler/jobstore.py WriteBehindJobStore. APScheduler reads and changes the jobs in memory; one writer thread writes a dirty map (one row or removal per job ID) to the same apscheduler_jobs table in one transaction. The start reads the file in a thread; the stop closes the writer in a thread. The pickle of each job state runs on the loop (small). A write of 1 s or more logs a warning that names the job store writer. Crash window: changes not yet written (milliseconds) are lost; the next start can repeat the last run of a job under the missed-run policy.
Other blocking calls (search 2026-12-09): skills/fetch.py measured the clone size (os.walk) on the loop every 0.25 s during a skill import: moved to a thread. Not fixed here (CPU work in pydantic_ai_harness, not file I/O, and a thread does not help under the GIL): FileStepStore.save_snapshot dumps and re-parses the whole history on the loop at each model cycle; latest_snapshot validates the whole history on the loop at each turn start; the ConversationSearch tool parses and validates all kept snapshots on the loop; pipeline turn finish dumps one turn's messages. These match AC2 of this task and need a separate fix (process pool or a smaller parse).

2026-12-09: the slow-commit tests run LoopWatch (0.5 s threshold): no stall with the write-behind store; with SQLAlchemyJobStore a stall whose stack names the job store commit. Remaining file I/O on the loop, not fixed here: repos/accepted.py read_record/store_record (per guard check or accept; small JSON) and the rmtree of the TemporaryDirectory in skills/fetch.py (per skill import). Commits f77342f4, 109bfbba on loop-stalls.

2026-12-09 review fix round (branch loop-stalls): the stop now waits 4 s at most for the writer (below the 5 s component stop budget) and clears _RUNNING, tracker and the context before the wait, so a cancelled stop leaves no state. A failed write retries once per RETRY_SECONDS (a new change does not end the wait), opens a new connection, and logs the traceback once per failure streak, then a warning at most each 5 min. add_job and update_job pickle the job before the memory change, so a job that cannot be pickled is refused as a whole. Review check on main: the component scenario with a 2 s commit on SQLAlchemyJobStore failed with a 12.0 s loop lag; the branch passes it.

2026-12-09: fix merged into main (WriteBehindJobStore; full check 5408 passed). Waits for a release to the VM and then the live install, and a live check (no scheduler stall in diagnostics over a day).

2026-12-09 12:28 UTC: deployed to the live install as 0.6.0 (VM first at 11:37). After start: migrations applied (code_retention 17 s), HA connected, link connected, /api/agents answers at once, HA host I/O pressure back under 2% within 3 minutes. Live check continues (observing).

2026-12-12 09:26 UTC live check (0.6.0, up about 41 h): 1 stall, 2026-12-12 04:22:58 UTC, 2.89 s, starved (GIL), stack: ha/client.py _read (async for frame in ws) -> json.loads of one HA websocket frame. Max lag otherwise small (recent max 5.5 ms). So the scheduler stalls are gone, and the one long stall is a large HA frame parse on the loop. AC3 not met yet (one stall above 2 s in 41 h). Next: parse large HA frames off the loop or bound the frame (find which HA call returned it: 04:22 UTC; the Heating Agent ran a long turn then).
<!-- SECTION:NOTES:END -->
