---
id: TASK-292.2
title: >-
  Model relay: record a cost for a call that times out or breaks, and use the
  configured timeout
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 18:10'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 474000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A relayed call has a fixed read timeout of 60 s. A call that times out or breaks after the send records cost 0, although the provider can bill it. Long calls without a stream also fail for this reason.

Source: code review of 2026-12-30, finding F2. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A relayed call whose read times out or whose connection breaks after the send records `cost_source = estimated` with a cost above 0.
- [x] #2 A connect error before the send still records cost 0.
- [x] #3 An unstreamed relayed call of 90 s passes with the default settings.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "relay"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A call that breaks or whose client leaves after the send costs an estimate; a call that never left costs nothing. Unstreamed calls can take 900 s. Reviewed by a model of another company. On main as 97176957 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
