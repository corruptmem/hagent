---
id: TASK-185
title: 'UI: find and fix slow ''Loading'' states'
status: To Do
assignee: []
created_date: '2026-12-07 01:12'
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
