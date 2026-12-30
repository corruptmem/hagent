---
id: TASK-292.13
title: 'Chat: store the option labels with each operator message'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 21:10'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 485000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The chat builds the option chips of an old message from the current declaration of the agent.

Source: code review of 2026-12-30, finding F14. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After a change of the declaration, the chips of an older operator message are the same as before.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "webui"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The app stores the option labels of the send time with each operator message. An older message whose declaration did not change gets its labels in the migration; the labels of the others are not known. On main in d1c46b65.
<!-- SECTION:FINAL_SUMMARY:END -->
