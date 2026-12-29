---
id: TASK-284
title: The UI shows Slow or Stalled after each start of the app
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 13:58'
updated_date: '2026-12-29 19:00'
labels:
  - app
dependencies: []
priority: low
type: bug
ordinal: 461000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
After each start, one gc.collect() blocks the event loop for 0.6 to 1.0 seconds (the freeze of the start objects in components/hagentd/src/hagent_app/__main__.py, TASK-234). The status of the app then shows Slow or Stalled, but nothing is wrong. The collection must stay before gc.freeze(): it frees the garbage of the start.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After a normal start the status does not show Slow or Stalled because of this collection
- [x] #2 A real stop of the event loop still shows
- [x] #3 The loop lag under normal load does not get worse, measured with scripts/loop_stops.py
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Landed 7af97226. The long garbage collection now runs before the app serves anybody; the second one visits 80,000 objects instead of 540,000 (stops at the start 440 to 909 ms before, at most 128 ms lag after). The status and the stall watch have no change.
<!-- SECTION:FINAL_SUMMARY:END -->
