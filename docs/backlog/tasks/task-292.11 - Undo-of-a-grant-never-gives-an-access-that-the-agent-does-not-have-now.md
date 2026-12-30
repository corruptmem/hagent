---
id: TASK-292.11
title: Undo of a grant never gives an access that the agent does not have now
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:46'
updated_date: '2026-12-30 16:20'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 483000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The undo compares targets, not the access that a call gets.

Source: code review of 2026-12-30, finding F12. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The undo of a grant on an agent with the level `none` changes no access, or it ends with `conflict`.
- [ ] #2 The property test of `undo.plan` has cases with a current level `none` and with `inputs.devices`.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
