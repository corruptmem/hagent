---
id: TASK-292.21
title: 'Integration: two installs with the same agent IDs in one HA'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 16:21'
labels:
  - review
  - integration
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 493000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A restore with `--new-identity` keeps the agent IDs. The second entry then gets no entities, and it can remove entities of the first one.

Source: code review of 2026-12-30, finding F22. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With two entries that hold the same agent ID, a removal in one entry leaves the entities of the other.
- [ ] #2 The install guide says what a `--new-identity` copy needs in the same HA, or the restore gives new agent IDs.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "integ"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
