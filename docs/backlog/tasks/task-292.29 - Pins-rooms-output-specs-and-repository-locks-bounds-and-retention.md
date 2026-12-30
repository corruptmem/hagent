---
id: TASK-292.29
title: 'Pins, rooms, output specs and repository locks: bounds and retention'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 16:20'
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
- [ ] #1 An unregister of an unknown repository name keeps nothing in memory.
- [ ] #2 After an unregister, the app holds no lock, timer or task for the key.
- [ ] #3 A closed pin older than `chat_days`, its replies and its post are deleted; an open pin keeps its post.
- [ ] #4 The pins, replies and pinned posts of a deleted agent are deleted.
- [ ] #5 A chat page of an agent with 100,000 closed pins takes less than 50 ms on the database thread.
- [ ] #6 More than N new pins of one agent in one hour get `rate_limited`.
- [ ] #7 A person can delete a room; its messages, members and news go.
- [ ] #8 The rooms that one agent made hold at most N MiB; the oldest messages go first.
- [ ] #9 `GET api/rooms` with 4,500 rooms takes less than 50 ms on the database thread.
- [ ] #10 More than N spec changes of one agent in 60 s get `rate_limited`, and HA gets no snapshot for them.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
