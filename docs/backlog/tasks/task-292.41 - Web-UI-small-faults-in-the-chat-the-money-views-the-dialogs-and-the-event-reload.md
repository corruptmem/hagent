---
id: TASK-292.41
title: >-
  Web UI: small faults in the chat, the money views, the dialogs and the event
  reload
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 21:11'
labels:
  - review
  - ui
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 513000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Low findings with small fixes.

Source: code review of 2026-12-30, findings F76, F77, F78, F79, F80, F81, F82, F83. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 During 10 chat events in 10 s, the changes list and the Approve button of a customised card stay.
- [x] #2 Two POSTs with the same client ID make one inbox item.
- [x] #3 Text typed during a send is in the box after the send.
- [x] #4 A `next_due_at` 10 days ahead shows the day and the time.
- [x] #5 The option values of an agent survive a reload of the page.
- [x] #6 An open request with no loaded card shows at the top of the chat.
- [x] #7 Section 18.14 describes the Services section of the panel.
- [x] #8 In each time zone the last bar is the budget day of the app.
- [x] #9 A failed cost request shows a dash and the error.
- [x] #10 The confirm button of the delete dialog of an agent is off while the request runs.
- [x] #11 The delete dialog names the count of sub-agents that the delete removes.
- [x] #12 40 `outputs` events in 10 s make at most 11 requests for one open query, and the screen shows a new value each second.
- [x] #13 A test fails for a topic that calls `invalidateQueries` directly.
- [x] #14 A change that the app makes after the first read and before `ready` shows with no other event.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "webui"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The small faults of the chat, the money views, the dialogs and the event reload are fixed. One client ID makes one message, also after a lost answer, a page reload or a restart of the app. Reviewed by a model of another company. On main in d1c46b65.
<!-- SECTION:FINAL_SUMMARY:END -->
