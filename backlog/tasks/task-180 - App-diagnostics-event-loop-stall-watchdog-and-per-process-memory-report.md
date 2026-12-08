---
id: TASK-180
title: 'App diagnostics: event-loop stall watchdog and per-process memory report'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-06 18:23'
updated_date: '2026-12-08 16:55'
labels: []
dependencies: []
ordinal: 223000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Live: the app event loop froze for 13.6 s once (a scheduler tick that normally takes 10 ms), and a code agent's 60 s run timed out because its HA calls waited on the main loop. The cause is unknown. The app container also grows from about 400 MB to more than 1.3 GB (with swap) over a day, and nothing shows which process or which part grows. Add diagnostics so that the next stall names the blocking call and memory growth can be located.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A watchdog thread detects when the main event loop does not run a heartbeat for longer than a threshold (default about 2 s, configurable) and logs the main thread stack once per stall, with the stall length when the loop recovers
- [x] #2 The watchdog has negligible cost when the loop is healthy and never blocks or crashes the app
- [x] #3 A management API route reports the memory of each process of the app container (main app and each code worker, with agent ID): RSS, swap and PSS where available, plus the container cgroup split of anonymous memory and file cache
- [x] #4 The route can optionally report the largest Python allocation sites of the main process (tracemalloc) when the operator enables it; tracing is off by default
- [x] #5 Loop lag (max and recent) and the memory figures are visible to the operator (API and a compact UI status line or diagnostics view)
- [x] #6 Tests cover stall detection with a deliberately blocked loop, the route output shape, and scope (no agent tool reaches the route)
- [x] #7 docs/api.md and DOCS.md updated; changelog fragment
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. New package hagent_app/diagnostics: LoopWatch (call_later heartbeat stamps monotonic time; daemon thread polls, logs one WARNING record with the main thread stack per stall and one record with the stall length on recovery; flags a starved watch thread (a call held the GIL, or the process did not run); re-arms faulthandler.dump_traceback_later about once per second as a C-level fallback for that case; keeps max lag and a window of recent lags).
2. Memory report: scan /proc in a thread (status VmRSS/VmSwap/RssAnon/RssFile, smaps_rollup Pss/SwapPss where readable), attribute subtrees of code worker chain PIDs and sandbox UIDs to agent IDs, label the main app and render workers, comm for others; cgroup v2 memory.stat/current/swap.current/max plus memory.pressure and cpu.stat throttle figures, v1 fallback, else available false. Roots injectable for tests.
3. tracemalloc opt-in by API toggle (not persisted): growth against the previous report; the baseline keeps grouped (size, count) per site, not a Snapshot. Only a trace that the app started is stopped.
4. DiagnosticsComponent first in default_components; routes GET api/diagnostics, PATCH api/diagnostics, GET api/diagnostics/memory; stall threshold changeable at run time by PATCH (default 2 s).
5. UI: Diagnostics section on the Settings page (loop line, threshold, trace toggle, memory on request in TableWrap), short help in help.ts.
6. Tests: blocked loop stall detection, recovery record, route shapes with fixture proc/cgroup trees, scope (no agent tool reaches diagnostics; ingress guard).
7. docs/api.md, hagent/DOCS.md, changes/TASK-180.md, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built hagent_app/diagnostics: LoopWatch (heartbeat 0.25 s, watch thread, one log record per stall with the loop thread stack, recovery record with the length, starved flag when the watch thread wakes late, faulthandler re-armed about once per second with 10 s timeout as the GIL fallback), memory report (/proc status and smaps_rollup per process, roles app/code_worker/sandbox/render_worker/child/other, agent by worker chain subtree or sandbox UID, cgroup v2 then v1 then available false), tracemalloc toggle with baseline and growth list. Routes GET/PATCH api/diagnostics, GET api/diagnostics/memory. Settings UI section Diagnostics. Threshold and trace are runtime-only (PATCH), not settings. Tests: app/tests/test_diagnostics.py (14), frontend Diagnostics.test.tsx (3). Not verified live.

Round 2 (review fixes): growth now compares with the previous report and keeps grouped figures as baseline (S1); starved wording names GIL or not-run process, and the cgroup report adds memory.pressure and cpu.stat throttle figures (S2); memory table in TableWrap with num cells, growth code wraps, checked at 360 px with the harness: no page overflow (S3); nits N1-N8 fixed (largest lag after the stalled beat, start drops an open stall, no re-arm after stop, watch thread ends when the loop closes, tests turn the faulthandler fallback off via a conftest fixture, tracemalloc keeps its frame count and frames need tracemalloc true, only an own trace is stopped, unique growth keys, shorter help). AC2 (cost and safety) and the live reads stay open for the first live run.

2026-12-08 backlog review: live check: the watchdog ran 21.7 h on 0.5.65 with 0 stalls, mean loop lag 1.4 ms, max lag 0.94 s, and no crash or log noise (GET api/diagnostics).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Added the event-loop watchdog, the memory report route and the Settings diagnostics view. Verified by the tests of the diagnostics package and by 21.7 h of live running with negligible lag.
<!-- SECTION:FINAL_SUMMARY:END -->
