---
id: TASK-292.29
title: 'Pins, rooms, output specs and repository locks: bounds and retention'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 17:58'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 501000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
These stores grow with the input of an agent and have no full bound. Some reads scan all rows.

Source: code review of 2026-12-30, findings F33, F34, F36, F37. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An unregister of an unknown repository name keeps nothing in memory.
- [x] #2 After an unregister, the app holds no lock, timer or task for the key.
- [x] #3 A closed pin older than `chat_days`, its replies and its post are deleted; an open pin keeps its post.
- [x] #4 The pins, replies and pinned posts of a deleted agent are deleted.
- [x] #5 A chat page of an agent with 100,000 closed pins takes less than 50 ms on the database thread.
- [x] #6 More than N new pins of one agent in one hour get `rate_limited`.
- [x] #7 A person can delete a room; its messages, members and news go.
- [x] #8 The rooms that one agent made hold at most N MiB; the oldest messages go first.
- [x] #9 `GET api/rooms` with 4,500 rooms takes less than 50 ms on the database thread.
- [x] #10 More than N spec changes of one agent in 60 s get `rate_limited`, and HA gets no snapshot for them.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Repository state goes with an unregister; closed pins and pins of deleted agents expire; 120 pins in an hour; a person can delete a room; 256 MiB of text and 500 rooms with recent changes for each creator; rooms come in pages; 600 output spec changes in 60 s. Reviewed by a model of another company. On main as 4ba2e811; the full check passed (7209 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
