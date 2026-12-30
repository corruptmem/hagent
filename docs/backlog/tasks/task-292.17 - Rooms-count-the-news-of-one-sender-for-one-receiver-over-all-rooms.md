---
id: TASK-292.17
title: 'Rooms: count the news of one sender for one receiver over all rooms'
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 489000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The quiet rule and the pair limit count each room alone. The receiver pays for each news item.

Source: code review of 2026-12-30, finding F18. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The news items that one sender makes for one receiver in an hour have one bound over all rooms.
- [ ] #2 A test of the quiet rule has a case with more than one room.
<!-- AC:END -->
