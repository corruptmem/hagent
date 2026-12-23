---
id: TASK-192
title: 'App: memory leak of brain file bytes in the brain commit'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 02:33'
updated_date: '2026-12-12 09:27'
labels:
  - performance
  - app
  - bug
  - observing
dependencies: []
priority: high
ordinal: 235000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app process grows about 200 to 350 MB per hour (324 MB at 19:15, 1.2 GB RSS plus 366 MB swap 3.5 h after a restart) and pushes the 5.7 GB HA host into swap, which causes multi-second event-loop stalls (watchdog: starved). tracemalloc over 33 minutes: 116 MB still alive in 265 blocks (about 440 KB each) allocated by repos/tree.py _read_open (data += chunk) via repos/brain.py:283 files() in a to_thread worker, called from RepoService.commit_brain (repos/service.py:515) via ConversationRunner brain commits. No BrainError or commit failure in the logs. Something keeps the read brain bytes alive after the commit. Other growth: step_persistence _store.py:441/964 (5 MB, 27k objects), ha/client.py json (3 MB), traceback/linecache (2 MB, 18k objects).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The retaining reference is found and removed; a test that runs many brain commits shows flat memory
- [x] #2 Other unbounded growth in the tracemalloc report is checked and fixed or explained
- [x] #3 Live: app RSS stays flat (within 100 MB) over 6 hours of normal agent work
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce: run many brain commits on a realistic tree with tracemalloc and look for retained tree.py bytes.
2. Find the live-only retainer: stall sampler frames, stored exceptions or log records, git timeouts, in-flight reads.
3. Remove the retaining reference; cap the os.read buffer at the file size.
4. Regression test: many brain commits under the live condition keep the traced tree.py bytes near zero.
5. Check the other growth entries (step_persistence store, HA client JSON, traceback/linecache) and the glibc arena growth.
6. Changelog fragment, report.

Round 3 (2026-12-09): 7. Soak test: 3 code agents with fake models run turns and brain commits against a fake HA with a steady state-event stream; measure RSS and tracemalloc diffs by traceback. 8. Check SQLite page cache and query results, unbounded caches, per-turn agents or clients, tasks that never end, subscriber lists, log handlers. 9. Fix the growing source; a test that fails on main shows bounded growth over N iterations. 10. Report with soak numbers before and after.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Findings (2026-12-07):
- No retaining reference found. Local tests: 20 full brain commits, a cancel during hash-object, and a git timeout in _tree_with each leave no traced tree.py bytes alive, before and after gc.collect().
- The 116 MB / 265 blocks in the live report match one full brain read of one agent in flight (a full commit read every brain file and held all bytes until the last hash-object). The conversation.py entries of the same report show a _commit_brain in progress (_save_brain -> _commit_brain -> _newest_complete). One snapshot cannot tell in-flight from retained; a second live report confirms it.
- Fix 1: brain.files skips files that main holds with the same blob ID (mode 100644). A full commit now keeps and hashes only new and changed files. The byte bound still counts every file read. gone is computed from found plus same.
- Fix 2: MALLOC_MMAP_THRESHOLD_=131072 in the s6 run script. Local test (3 concurrent agents, 50 runs x 5 files): exact-size reads of 200-900 KB in threads give 760 MB RSS with 0 B traced; with the fixed threshold 123 MB. MALLOC_ARENA_MAX=2 alone: 650 MB.
- AC2: step_persistence and conversation.py entries are in-flight snapshot loads; ha/client JSON is the state cache (bounded by entities); traceback/linecache is bounded by source files; PartCache and work_log caches are bounded.

Round 2 (review fixes): the file bound of brain.files counts the files in same too (B1, it was bypassed by the known-blob shortcut). The mmap threshold is a candidate measure, not a proven cause (S1): local probes with the shipped read path show flat RSS with and without it. New tests: file bound with same files, path in main with mode 100755 or 120000, batch commit with runs, SHA-256 repository. S2 (_newest_complete per commit) is a separate task.

Live check after 0.5.60 (2026-12-07): app RSS 242 MB at 03:11, 382 MB at 04:12, then 365-367 MB from 04:18 to 04:30. Tracemalloc 04:13-04:30: Python allocations still live grew 2.5 MB. Largest growth: AgentDefinition validation in a worker thread (agents/store.py via definition.py) and decoded HA websocket messages (ha/client.py). Both grow by about 1-2 MB per hour, so they do not explain the RSS rise. AC3 (RSS flat over 6 h) stays open.

06:31 UTC: app RSS 405 MB plus 7 MB swap (about 22 MB per hour since 04:30, against about 280 MB per hour before 0.5.60). No loop stall since 03:11; max lag 0.48 s. Host swap 1396/1888 MB, almost all outside the app.

09:31 UTC (6 h 20 min after restart): app RSS 445 MB plus 4 MB swap. Growth rate: 22 MB/h (04:30-06:31), 12 MB/h (06:31-09:31). From 03:11: +207 MB, so AC3 (within 100 MB over 6 h) is not met strictly; after the first-hour warm-up (04:30 onwards) +82 MB over 5 h. No loop stall since 03:11, max lag 0.48 s. Next step if growth continues: a native heap report (malloc_info / smaps_rollup of the app) in diagnostics.

2026-12-08 backlog review: AC3 not met: after 21.7 h on 0.5.65 the main process has RSS 623 MB plus 229 MB swap (start about 240 MB). The container uses 1.65 GB (anon 731 MB, file 757 MB).

2026-12-08 backlog review: back to To Do: the shipped fixes did not stop the growth (see the note above), so the task needs more work, not only observation.

2026-12-08 backlog review: correction: In Progress, label observing. The next step waits for more live memory data (RSS, swap and tracemalloc growth over time) before more work.

Live 2026-12-09 08:16 UTC (0.5.65, up since 2026-12-07 19:13, about 37 h): hagent container memory_usage 1.19 GB (Supervisor stats; was RSS 623 MB + 229 MB swap on 2026-12-08). HA host: 67 MB free, swap 1,406 of 1,888 MB used; the operator saw hagent semi-frozen; GET api/diagnostics/memory timed out after 30 s. The lead restarted the app for relief at about 08:18 UTC.

08:18 UTC restart done (via the MCP restart; outcome reported unknown, but logs show a clean start): memory_usage 334 MB after start; host swap 1,020 MB. Until the fix is deployed, the lead watches memory and restarts before swap pressure.

2026-12-09 08:30-08:49: root cause of the I/O saturation and the UI timeouts: hagent.db was 12 GB, 9.2 GB of it pipeline turns of two deleted agents. Removed by hand and VACUUMed to 2.3 GB; after the start, HA host I/O pressure under 1%, /api/agents answers at once. Follow-up TASK-219 makes the cleanup automatic.

Round 3 (2026-12-09), soak tests local (no live access):
- Cause: no reference leak. A code turn parses and writes the whole conversation history (snapshot load in history() and again in _commit_brain via _newest_complete; snapshot save). The transient peak grows with the history (3 concurrent turns: 211 MB traced peak, 65 MB in use between turns). glibc keeps the freed memory (free-held); one live block above a free area stops the heap shrinking. RSS grows to the largest peak and stays.
- Evidence: soak with 3 code agents (fake model, real repos and brain commits, fake HA with a state stream). Live mmap threshold, 150 rounds (450 turns): anon RSS 241 -> 469 MB, glibc in use 62 -> 65 MB, free-held 5 -> 194 MB; one malloc_trim(0) at the end: 281 MB. Without the mmap threshold: worse (free-held 155 MB after 30 rounds, against 36 MB with it). MALLOC_ARENA_MAX=2 changed nothing (456 MB). Heap growth by phase (sequential turns): snapshot saves 23 MB, snapshot loads 16 MB, of 47 MB.
- Ruled out: worker invocations (12,000 invocations: +5 MB anon, flat); AgentDefinition parse in threads (20,000: flat); per-turn Pydantic AI agents with 30 tools (2,000: flat); SQLite (one connection, cache 2 MiB, mmap_size 0: the 12 GB file counted in the cgroup file cache, not in the app RSS). Bounded: step store key index (_KEY_INDEX_RUNS), PartCache, rules context cache, state cache, json_schema lru_cache(512).
- Fix: common/heap.py HeapTrim: malloc_trim(0) in a thread after each code turn, one at a time (ConversationParts.release_memory). _commit_brain uses _newest_complete_id (snapshot states only): one history parse per turn, not two. Diagnostics memory report gets a heap section (mallinfo2 in use, free-held, trims).
- After: same soak, 150 rounds: 240 -> 294 MB (rounds 30-149: +19 MB, before +160 MB).
- Tests that fail on main: test_each_turn_parses_the_history_once, test_each_turn_releases_the_free_memory.

Round 3 review fixes: libc loads as libc.so.6 first (find_library runs ldconfig and can find nothing); the cache expiry compaction trims too; a brain file read asks os.read for the file size, not the 16/64 MiB limit (test fails on main: 64 MiB peak for a 1 KB file). Trim cost: 53 ms to give back about 500 MB of fragmented heap. No periodic reader of the pipeline tables: their reads are keyed by agent or turn and run per pipeline turn or per UI request (inspection search). Production store is history_store (LockedFileStepStore), so the cheap snapshot check applies live.

2026-12-09: fix merged into main (full check 5468 passed); released in 0.6.0. AC3 stays open until the live check (rss_anon slope, heap.trims) after the deploy.

2026-12-09 12:28 UTC: deployed to the live install as 0.6.0 (VM first at 11:37). After start: migrations applied (code_retention 17 s), HA connected, link connected, /api/agents answers at once, HA host I/O pressure back under 2% within 3 minutes. Live check continues (observing).

2026-12-12 09:26 UTC live check (0.6.0, app up since 2026-12-10 16:36, about 41 h): app RSS 349 MB (anon 336 MB), swap 26 MB; container cgroup 706 MB (peak 1.22 GB, includes file cache); heap in use 97 MB, 63 trims. Before the fix, 0.5.65 after 37 h: RSS 623 MB + 229 MB swap, container 1.19 GB. The RSS 334 MB after a start (2026-12-09) and 349 MB after 41 h: flat within 100 MB. AC1 deviation: the cause was no retaining reference but glibc arena fragmentation from transient history parses; the fix (trims, smaller reads) and the soak test (150 rounds flat) cover it.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Cause: no reference leak; transient whole-history parses and writes in each code turn fragmented the glibc arenas. Fix in 0.6.0: malloc_trim after the peaks (cache expiry compaction too), brain file reads sized to the file, mmap threshold. Soak: 150 rounds, +19 MB instead of +160 MB. Live 2026-12-12 after 41 h: app RSS 349 MB, swap 26 MB (was 623 MB + 229 MB after 37 h before the fix).
<!-- SECTION:FINAL_SUMMARY:END -->
