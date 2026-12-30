---
id: TASK-292.16
title: 'Request cards: no approval by a click that was meant for another card'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 21:10'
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
- [x] #1 A press on Approve less than 500 ms after the card appeared or moved does nothing.
- [x] #2 A new entry does not move the list while the pointer or a touch is on an open request card; the "new message" control shows.
- [x] #3 The same helper guards Undo, Revert and Delete of a version.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "webui"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Approve, Undo, Revert and Delete take no press in the first 500 ms after the button appeared or moved. The list does not move while a pointer or a touch is on an open card. Proof: settled.test.tsx, in a simulated browser; no check on a real phone. On main in d1c46b65.
<!-- SECTION:FINAL_SUMMARY:END -->
