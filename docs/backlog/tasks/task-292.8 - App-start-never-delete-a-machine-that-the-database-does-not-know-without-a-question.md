---
id: TASK-292.8
title: >-
  App start: never delete a machine that the database does not know without a
  question
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 16:19'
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
- [ ] #1 A start with an empty database leaves each existing machine and version in Incus, stopped, and the log and the UI name them.
- [ ] #2 A machine made by another install (another installation ID) is never changed.
- [ ] #3 The operator can delete or adopt an unknown machine; without a decision it goes after N days.
- [ ] #4 The restore section of the install guide says what happens to machines of agents that the export does not hold.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
