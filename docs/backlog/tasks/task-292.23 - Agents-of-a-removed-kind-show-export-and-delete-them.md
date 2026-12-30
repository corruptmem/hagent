---
id: TASK-292.23
title: 'Agents of a removed kind: show, export and delete them'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:48'
updated_date: '2026-12-30 16:21'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 495000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Such an agent holds its name and its skills, and no screen shows it.

Source: code review of 2026-12-30, finding F25. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The agents list shows each agent that the app cannot run, with export of its definition and delete.
- [ ] #2 After the delete, the name is free and its skills are not "in use".
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "router"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
