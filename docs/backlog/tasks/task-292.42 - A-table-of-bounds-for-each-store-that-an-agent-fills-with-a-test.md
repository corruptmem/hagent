---
id: TASK-292.42
title: 'A table of bounds for each store that an agent fills, with a test'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 16:20'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: task
ordinal: 514000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Several findings of the review have one cause: no list says which store has which bound.

Source: code review of 2026-12-30, finding D2. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The design holds the table, and each row names the code that applies the bound.
- [ ] #2 A test reads the schema and fails for a table with an `agent_id` column that the table does not list.
- [ ] #3 The delete of an agent removes its rows from each listed table, or the table says why not.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
