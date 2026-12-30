---
id: TASK-292.45
title: 'Default agent: a message of a connected program has its own frame and rule'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 16:21'
labels:
  - review
  - security
  - default-template
dependencies: []
parent_task_id: TASK-292
priority: medium
type: enhancement
ordinal: 517000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The model sees such a message in the frame of an operator message.

Source: code review of 2026-12-30, finding D9. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The prompt of an item with the cause `outside` holds the text inside a data frame with the name of the program.
- [ ] #2 The instructions say what such a message can and cannot approve.
- [ ] #3 A scene with a real model checks that the agent asks the operator before a risky action that a program requested.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "cli"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
