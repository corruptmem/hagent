---
id: TASK-292.16
title: 'Request cards: no approval by a click that was meant for another card'
status: To Do
assignee: []
created_date: '2026-12-30 04:47'
labels:
  - review
  - security
  - ui
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 488000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A new card can move the buttons while the operator presses one.

Source: code review of 2026-12-30, finding F17. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A press on Approve less than 500 ms after the card appeared or moved does nothing.
- [ ] #2 A new entry does not move the list while the pointer or a touch is on an open request card; the "new message" control shows.
- [ ] #3 The same helper guards Undo, Revert and Delete of a version.
<!-- AC:END -->
