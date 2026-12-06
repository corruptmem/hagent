---
id: TASK-180
title: 'App diagnostics: event-loop stall watchdog and per-process memory report'
status: To Do
assignee: []
created_date: '2026-12-06 18:23'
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
- [ ] #1 A watchdog thread detects when the main event loop does not run a heartbeat for longer than a threshold (default about 2 s, configurable) and logs the main thread stack once per stall, with the stall length when the loop recovers
- [ ] #2 The watchdog has negligible cost when the loop is healthy and never blocks or crashes the app
- [ ] #3 A management API route reports the memory of each process of the app container (main app and each code worker, with agent ID): RSS, swap and PSS where available, plus the container cgroup split of anonymous memory and file cache
- [ ] #4 The route can optionally report the largest Python allocation sites of the main process (tracemalloc) when the operator enables it; tracing is off by default
- [ ] #5 Loop lag (max and recent) and the memory figures are visible to the operator (API and a compact UI status line or diagnostics view)
- [ ] #6 Tests cover stall detection with a deliberately blocked loop, the route output shape, and scope (no agent tool reaches the route)
- [ ] #7 docs/api.md and DOCS.md updated; changelog fragment
<!-- AC:END -->
