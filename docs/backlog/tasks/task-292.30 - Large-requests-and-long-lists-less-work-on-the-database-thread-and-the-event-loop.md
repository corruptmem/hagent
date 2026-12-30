---
id: TASK-292.30
title: >-
  Large requests and long lists: less work on the database thread and the event
  loop
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 20:11'
labels:
  - review
  - performance
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 502000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The review measured stops of 0.05 s to 15 s in eight paths: invocation results, changed entities, chat pages, radio streams, skill previews, unstreamed model replies and A2A cards.

Source: code review of 2026-12-30, findings F35, F38, F39, F40, F41, F42, F43. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 16 refused results of 98,000 values at the same time delay a write of another agent by less than 100 ms.
- [x] #2 A result that fails the schema still gets `bad_request`, and the item stays open.
- [x] #3 `GET .../outputs/changed` with 100 record outputs of 2,000 writes each holds the database thread for less than 100 ms at a time.
- [x] #4 A chat page of an agent with 20,000 posts and 20,000 operator items takes less than 10 ms on the database thread.
- [x] #5 One write of 2,500 records with 50 open streams stops the event loop for less than 50 ms at a time.
- [x] #6 A preview of the worst-case archive inside the size limits stops the event loop for less than 50 ms.
- [x] #7 The scan of one skill ends after a time bound with a warning.
- [x] #8 A reply above the limit ends with an error for the machine, and the meter records the call with an estimate.
- [x] #9 A reply of 16 MiB stops the event loop for less than 50 ms.
- [x] #10 100 card reads of a 1 MiB card stop the event loop for less than 50 ms in sum.
- [x] #11 A card with 100,000 nested lists gives a 502, not a 500.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "perf"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Large requests and long lists no longer hold the event loop or the database thread. Large bodies, replies, cards, streams and the scan of a skill run in workers with bounds. Paid searches in whole replies still count. Two reviews by a model of another company. One case costs more than before: one new record with 100 full sensors takes 36 ms of database time, before 13 ms. Proof: test_channel_cpu.py and the tests in the report. On main in 44536a4b.
<!-- SECTION:FINAL_SUMMARY:END -->
