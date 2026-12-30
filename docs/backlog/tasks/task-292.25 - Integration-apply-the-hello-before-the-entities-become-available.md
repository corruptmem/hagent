---
id: TASK-292.25
title: 'Integration: apply the hello before the entities become available'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 18:23'
labels:
  - review
  - integration
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 497000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
At each reconnect, each entity first writes its old value as a live state. A state trigger can fire on it.

Source: code review of 2026-12-30, finding F28. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After a reconnect, no entity writes a state from before the drop (a test records the `state_changed` events).
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "integ"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
After a reconnect the entities wait for the new values of the app, so no old state reaches HA. Reviewed by a model of another company. On main as 3fb2dd99 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
