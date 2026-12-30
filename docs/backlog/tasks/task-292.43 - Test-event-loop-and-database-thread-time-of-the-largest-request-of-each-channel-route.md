---
id: TASK-292.43
title: >-
  Test: event-loop and database-thread time of the largest request of each
  channel route
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 20:11'
labels:
  - review
  - performance
dependencies: []
parent_task_id: TASK-292
priority: medium
type: task
ordinal: 515000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app has one event loop and one database thread for all agents. No test measures the work of one request.

Source: code review of 2026-12-30, finding D3. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A parametrised test sends the largest accepted body to each channel route and fails above 50 ms of event-loop stop.
- [x] #2 The same test fails above a bound of database-thread time for one call.
- [x] #3 A new channel route with no entry in the test fails the check.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "perf"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
test_channel_cpu.py sends the largest body to each channel route and checks the time of the event loop and of the database thread. A new route with no entry fails it. On main in 44536a4b.
<!-- SECTION:FINAL_SUMMARY:END -->
