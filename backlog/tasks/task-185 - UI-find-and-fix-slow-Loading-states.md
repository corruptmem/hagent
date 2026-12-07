---
id: TASK-185
title: 'UI: find and fix slow ''Loading'' states'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-07 01:12'
updated_date: '2026-12-07 03:09'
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
- [x] #1 A measured breakdown of the slow cases, with the cause of each
- [x] #2 Each screen shows cached or skeleton content at once and real content within a few hundred ms on a normal turn
- [ ] #3 Slow API routes found by the measurement are fixed or moved off the event loop
- [x] #4 Tests cover the changes; npm run check passes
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

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merge into ui-batch and review fix round (commits 9136e189 merge, 2f946294, 8a1fd699, 7adadf0d).
- Merge: Chat.tsx keeps the TASK-183 layout and uses useAgentKind; main.tsx keeps the query defaults, the preload and theme/fonts.css.
- S2: freshReady() gates useFreshKeys until the background refetch of a cached list ends.
- S3: the open steps take only the parts from the full turn. S4: the full-turn query starts from the polled turn in the cache (initialData).
- S5: prefetchChat uses query() with staleTime static. The Goal and Plan views do not refetch the head page on mount.
- S6: chunkReload.ts reloads once on a failed screen chunk (sessionStorage flag).
- N1: Send waits for the agent state (agentLoading). N2: a 404 of the agent forgets the stored kind; a cached agents list wins over it; queries do not retry a 4xx except 408 and 429. N3: turn_ended invalidates codeKeys. N4: parts, full turns and the polled turn keep 2 min in the cache. N5, N7 done. N6 not done.
- Open question 3: the knowledge, skills, definition, triggers and outputs views load as chunks. Main bundle 151 to 143 KB gzip.
- Found in the merge check: the turn outline above the scroll box caused cold CLS 0.168 (loading) and 0.048 (merge). The outline is now inside the box: 0.033. The screen fade waits while a chunk loads.
- Timing (heavy=30, latency=300, 4x CPU, median of 5): equal to the loading branch within noise. AC #3 (loop stalls) stays open.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Brief conversation pages, chat prefetch, query defaults, code splitting, skeleton; review fixes merged with ui-batch. AC3 (event-loop stalls) moved to TASK-188 and TASK-192/193. Released in 0.5.60.
<!-- SECTION:FINAL_SUMMARY:END -->
