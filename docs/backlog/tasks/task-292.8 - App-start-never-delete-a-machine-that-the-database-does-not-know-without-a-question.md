---
id: TASK-292.8
title: >-
  App start: never delete a machine that the database does not know without a
  question
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 18:23'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: high
type: bug
ordinal: 480000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The app start deletes each managed machine with no agent in the database, with all its versions. An empty data folder, the restore of an older export or a second install on the same Incus then loses machines for good. No second copy exists.

Source: code review of 2026-12-30, finding F9. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A start with an empty database leaves each existing machine and version in Incus, stopped, and the log and the UI name them.
- [x] #2 A machine made by another install (another installation ID) is never changed.
- [x] #3 The restore section of the install guide says what happens to machines of agents that the export does not hold.
- [x] #4 The operator can delete or adopt an unknown machine; without a decision it stays, stopped
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Changed criterion: hagent never deletes an unknown machine by itself, because a wrong or lost database must not cost the data of an agent.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Each machine has the installation ID of its app. A start stops and names a machine that the database does not know; a person deletes or adopts it. A machine of another installation never changes. An update gives known machines the ID and they go on. Tested with a fake Incus only. Reviewed by a model of another company. On main as 3fb2dd99 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
