---
id: TASK-292.36
title: >-
  Integration: small faults in the cost sensor, Assist, the back-off and
  `hagent.invoke`
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 16:21'
labels:
  - review
  - integration
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 508000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Low findings with small fixes.

Source: code review of 2026-12-30, findings F69, F70. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The sensor "Cost today" sets `last_reset`, and its statistics sum in HA grows by the spend of each day.
- [ ] #2 The Assist entity goes when Assist was turned off while the entry was not loaded.
- [ ] #3 The back-off of the link starts again only after a stable connection.
- [ ] #4 `hagent.invoke` accepts a date in `data` or gives a clear error.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "integ"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
