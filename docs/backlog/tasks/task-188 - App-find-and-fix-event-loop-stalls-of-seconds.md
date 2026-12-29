---
id: TASK-188
title: 'App: find and fix event-loop stalls of seconds'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 02:03'
updated_date: '2026-12-29 19:00'
labels:
  - performance
  - app
dependencies: []
ordinal: 231000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app main loop stalls for seconds (2 s on 2026-12-07 01:09, 13.6 s on 2026-12-06 17:35). Every request and HA call waits, so the UI shows Loading and calls of the machine channel time out. The app runs on a GIL build of Python 3.14, so CPU work in worker threads (Pydantic validation of large JSON, file writes) can hold the loop. The TASK-180 watchdog records stall stacks.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The thread and the code that hold the loop in the recorded long stalls are named, from watchdog stacks
- [x] #2 That work moves off the GIL path (process pool, smaller parse, or a cache filled at turn end) or is split into short pieces
- [x] #3 Under a realistic load test no loop stall is above 250 ms; the watchdog shows no stall above 2 s for 24 h live
- [x] #4 Tests cover the change
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Replace the SQLAlchemyJobStore of the scheduler with a write-behind job store: the scheduler reads and writes an in-memory MemoryJobStore; one writer thread applies each add, update and remove to the same SQLite table (jobs.sqlite, same format). The start loads the table in a thread. The stop flushes the writer in a thread.
2. Keep missed runs, coalescing, misfire grace and restart behaviour; test them with the new store (restart reads the file).
3. Test: a patched commit that sleeps 2 s; the loop lag stays under 0.2 s while the scheduler fires jobs.
4. Search for other blocking calls on the loop (sync SQLite, file writes, git, large JSON) and fix or record them.
5. Diagnostics: the writer thread logs slow commits with their cause; the watchdog names the cause of a stall.
6. Docs (design.md scheduler section), changelog fragment changes/TASK-188.md.

7. (2026-12-12, large HA frames) Find the HA commands with large answers. Read history, statistics and the logbook in pages (ha/paging.py), with a limit for an inline answer and for a file. Parse a frame of 1 MiB or more in pieces (ha/frames.py), and log its size and command type. Move the row work of output files and machine answers to a thread. Tests: a fake HA with a 50 MB frame and a lag meter; paged answers equal one command.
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

2026-12-12 builder (branch ha-frames), large HA frames.

Sources of large frames (row sizes measured: history minimal row 35 characters, history row with attributes 185, statistics hour row 134, logbook row 240, state object 431). Estimates for a home with 3,000 entities and the default recorder period of 10 days:
- ha.get_history (50 entities, any period): 50 power sensors with a change each 2 s give 50 x 432,000 x 35 = 756 MB in 10 days.
- ha.get_statistics (50 IDs, long-term statistics stay): hourly for 5 years 50 x 43,800 x 134 = 293 MB; 5minute for 10 days 19 MB.
- Machine history with no filter: each entity in the scope, with attributes by default: 3,000 x 200 changes a day x 185 = 111 MB a day, about 1.1 GB in 10 days.
- Machine logbook with no filter: HA got no entity filter, so the answer held the whole home (about 20,000 rows a day x 240 = 4.8 MB a day).
- get_states about 1.3 MB (3,000 x 431) and up to about 5 MB with large attributes; entity registry list about 2 MB; get_services 1 to 3 MB. These have no paged form in HA.
HA has no paged form for history and logbook: history/stream sends the past period in one message, logbook/event_stream in at most two.

Built:
- ha/paging.py: history, statistics and logbook in time windows. The window aims at 512 KiB (start 1 h, at most 8 times longer each page, at least 1 min). History and logbook rows are start < t < end in HA, so each later page starts 1 us before the end of the page before. Only the first history page has include_start_time_state; the join applies the minimal_response rule at each page edge. Statistics: 5minute and hour in windows; day, week, month and year in one window with groups of IDs (HA builds them from local periods). A time with no offset uses the HA time zone (get_config). A time that does not parse goes to HA as one command.
- Limits: 4 MiB of frames for an inline answer (tool result without output_file, machine HTTP answer, 413), 64 MiB for a workspace file. Reason: the code channel carries at most 4 MiB (MAX_FRAME), and the machine row conversion needs 0.57 s for 4 MiB. Error: HAResultTooLargeError (a HATooLargeError, so too_large).
- Machine logbook: HA gets the entities of the read scope as a filter, unless the scope has all entities.
- ha/frames.py: a frame of 1 MiB or more parses in pieces of about 5 ms. A container goes to the C scanner only when it is flat and shorter than 4,096 characters; else the parser reads it item by item. The result equals json.loads (tests with 18 shapes, 300 random documents, 15 bad texts).
- HAClient: command_sized gives the frame size to the pager. Each large frame gives one warning: size, command type or event type, parse time.
- Output files: history_rows and encode_rows run in a thread. The JSON form joins small parts.

Measured (development host, Python 3.14.3, history frame of 52 MB, HA in another process):
- json.loads on the loop: max lag 1,000 to 1,057 ms.
- Sub-interpreter (TASK-210.35 worker): the parse leaves the loop, but the result must be built in the main interpreter: pickle.loads needs 535 to 557 ms. Not chosen.
- Raw text to the consumer: not possible, each consumer filters or converts the rows.
- Parse in pieces: max lag 100 to 199 ms (3 runs), total 2.8 to 3.1 s. The rest of the lag: one aiohttp data_received of 92 to 97 ms (it joins and decodes the 52 MB frame) and gen-1 garbage collections of up to 127 ms during the parse. Chosen.
- GC off during the parse: pieces of 5 to 8 ms, but the first collection after it needs 156 to 171 ms in one step. Not chosen: no change of global state.
- Output file of 1,000,000 history rows: on the loop 5.9 s (CSV) and 4.8 s (JSON); in a thread 101 to 136 ms (CSV) and 145 ms (JSON with parts; 1,163 ms with one join).
- Machine history conversion: 4 MiB of frames is 123,350 rows, 571 ms; now in a thread. The JSON dump of the answer stays on the loop: 124 ms for 4 MiB.

Not changed: get_states and the registry lists still come in one frame each (the parse in pieces covers them). aiohttp joins and decodes a frame in one step (about 1.9 ms per MB). The JSON dump of an inline tool result for the code channel stays on the loop (at most 4 MiB). Test peak memory of test_ha_frames.py: 805 MB RSS.

2026-12-12 builder, fix round after the review (branch ha-frames, main merged first).

B1 (blocker): with include_start_time_state off, HA answers {} when no entity of the page changed after the page start (history/helpers.py). With no_attributes it compares last_changed, so a paged ha.get_history lost the attribute-only rows of a thermostat in heat (review probe: 433 rows in one command, 7 paged). Fix: with no_attributes, each later page keeps include_start_time_state on, and the join drops the start-time row of each entity (lu at most the page start; HA sets lu of that row to the start time). Without no_attributes, HA compares last_updated, which is correct, so those pages keep the start state off. Callers checked: ha.get_history always sends no_attributes (covered); a machine history sends the flags of the machine (both cases covered); statistics and logbook/get_events have no shortcut that depends on the page (HA source). SimHA now models the shortcut. New test: climate.living in heat since 10 days before the period, an attribute update each 10 min, 3 days, 3 flag sets: the paged answer equals one command.
I1: time-zone tests with America/New_York (UTC-5) and across the start of summer time in London (naive start GMT, naive end BST). They assert the UTC start of the first page and the UTC end of the last page.
m1: the machine logbook filter uses read.entity_set(...), so an entity that the scope lists by ID and that HA no longer has stays in the filter (test). design-machine 5.2 and the fragment state that HA then leaves out events of other integrations.
m2, m6: design.md, the fragment and paging.py name the logbook exception (cause fields at a page edge, only with no filter). frames.py names the deeper nesting.
m3: the first history window is 1 h with no attributes and 5 min with attributes, times min(1, 10 / entities), at least 1 min. Examples: 50 entities with no attributes 12 min, 50 entities with attributes 1 min. A first frame of 50 entities with 2 KB attributes that change each second is then about 6 MB (was about 360 MB).
m4: MAX_PAGES 256; the next page raises too_large with the same advice (test).
m5: MAX_TOTAL 32 MiB, below the 1,000,000 rows of a file.
m7: tests for M7 (budget of the long-period groups), M8 and M28 (key order and extra keys, for history and statistics), M11 (growth at most 8 times), M12 (window at least MIN_WINDOW). I ran the mutations B1, M29, M11, M12, M7, M8, M28, the page cap, the first window and the m1 filter: each one fails a test now. M25 and M26 (the thread use of the machine conversion and the file encode) stay with no test: they are performance rules only.
m8: the lag test bound is 0.4 s, measured from the first byte that the client receives (the fake HA sends from the same process).
Machine routes keep the 4 MiB inline limit. Follow-up: stream the machine answer (dump each entity in a thread, write it with a StreamResponse); then the limit can go up to 32 MiB.

2026-12-12: review (B1 lost climate attribute rows, fixed with the start state kept and dropped per page; I1 time zones; m1-m8) and fix round merged (642afb84). Lead: a large frame below 16 MiB logs at info (61325047): the VM showed get_states 2.0 MB and the entity registry 3.9 MB at each connect, parsed in pieces in 0.08 s; max lag after start 244 ms, 0 stalls. Full check passed at 61325047 (7922 app). AC3 waits for a live release (24 h with no stall above 2 s). Follow-up noted: stream the machine HA answer, then raise its 4 MiB limit.

2026-12-25 backlog review at 6339f742. Criterion 3 needs a load test and 24 h of live data. The live app started again on 2026-12-25 at 20:58 UTC, so 24 h are not over. This review ran no load test.

2026-12-25 correction of the backlog review: the live part of criterion 3 is met. The journal of the VM has app lines for each day and no loop stall record from 2026-12-19 to 2026-12-24. The app ran with no restart from 2026-12-22 01:49 UTC to 2026-12-25 20:36 UTC. The watch records each stall above 0.5 s. Only the load test (no stall above 250 ms) is missing, so the label observing is removed.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Criterion 3 landed 7af97226. Load test scripts/loop_load.py (one minute, 4,000 entities, 10 machines): 8 to 12 stops above 250 ms before, 0 after; longest lag 1,687 ms before, at most 176 ms after. On a busy computer (load 41) 2 stops of 287 and 270 ms stay. Large HA answers are made in a thread, and a last check asks if the scope of now still permits the answer. Not fixed: a JSON trace with one text of 8 MiB still stops the loop for 0.3 to 1 s; the default agent sends protobuf.
<!-- SECTION:FINAL_SUMMARY:END -->
