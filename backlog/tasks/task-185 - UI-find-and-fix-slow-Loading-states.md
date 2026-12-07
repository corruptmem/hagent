---
id: TASK-185
title: 'UI: find and fix slow ''Loading'' states'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-07 01:12'
updated_date: '2026-12-07 01:17'
labels:
  - frontend
  - performance
dependencies: []
ordinal: 228000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The management UI sometimes shows 'Loading' for seconds. For an app of this size each screen should show content within a few hundred ms. Measure where the time goes (Ingress, API route latency on the app, event-loop stalls, query waterfalls, bundle and code splitting, cache settings in TanStack Query, refetch on focus), then fix the causes.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A measured breakdown of the slow cases, with the cause of each
- [ ] #2 Each screen shows cached or skeleton content at once and real content within a few hundred ms on a normal turn
- [ ] #3 Slow API routes found by the measurement are fixed or moved off the event loop
- [ ] #4 Tests cover the changes; npm run check passes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Measure. Python: fixture code agent with 300+ runs and 10 heavy turns; time the conversation page cold and warm, and record the largest event-loop gap with a ticker coroutine (GIL build: worker-thread CPU starves the loop). Front end: harness option for 10 heavy turns and a simulated latency; Playwright timing of time to content, long tasks; bundle sizes.
2. Fix the server costs that the measurement shows (for example runs() reading every run.json per request, many db.run round trips per turn).
3. Fix the request waterfall of the chat screen (agent query before conversation query) and other isPending gates.
4. Show cached data at once: staleTime/gcTime defaults, placeholderData where the key changes.
5. Shrink the first chat page if the measurement shows payload or render cost (fewer turns first, or a lighter part form), keeping what stepGroups needs.
6. Code-split heavy route screens (CodeView, Trace, Settings, Pipeline, knowledge), not the chat views.
7. Tests, docs (frontend/README.md, docs/api.md if the API changes), changes/TASK-185.md, report.
<!-- SECTION:PLAN:END -->
