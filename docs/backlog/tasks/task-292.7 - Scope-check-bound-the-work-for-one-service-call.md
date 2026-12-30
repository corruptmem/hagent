---
id: TASK-292.7
title: 'Scope check: bound the work for one service call'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 17:47'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 479000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The scope check of a very large service call runs too long on the event loop.

Source: code review of 2026-12-30, finding F8. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A service call with data above a size bound is refused in less than 50 ms of event-loop time.
- [x] #2 A test measures the longest event-loop stop during the largest service call that the channel accepts.
- [x] #3 A service call with normal data behaves as before.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A service call has bounds for text, parts and values before any other check. The longest stop of the event loop at the bounds was 22 ms (limit 50 ms). A call above a bound gets a denied audit row and no HA command. Reviewed by a model of another company. On main as f972fa5e; the full check passed (7181 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
