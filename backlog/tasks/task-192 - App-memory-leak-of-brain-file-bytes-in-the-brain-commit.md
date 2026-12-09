---
id: TASK-192
title: 'App: memory leak of brain file bytes in the brain commit'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 02:33'
updated_date: '2026-12-09 08:51'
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
- [ ] #1 The retaining reference is found and removed; a test that runs many brain commits shows flat memory
- [ ] #2 Other unbounded growth in the tracemalloc report is checked and fixed or explained
- [ ] #3 Live: app RSS stays flat (within 100 MB) over 6 hours of normal agent work
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Reproduce: run many brain commits on a realistic tree with tracemalloc and look for retained tree.py bytes.
2. Find the live-only retainer: stall sampler frames, stored exceptions or log records, git timeouts, in-flight reads.
3. Remove the retaining reference; cap the os.read buffer at the file size.
4. Regression test: many brain commits under the live condition keep the traced tree.py bytes near zero.
5. Check the other growth entries (step_persistence store, HA client JSON, traceback/linecache) and the glibc arena growth.
6. Changelog fragment, report.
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
<!-- SECTION:NOTES:END -->
