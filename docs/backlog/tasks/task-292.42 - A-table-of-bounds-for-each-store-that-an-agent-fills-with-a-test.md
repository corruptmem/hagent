---
id: TASK-292.42
title: 'A table of bounds for each store that an agent fills, with a test'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 17:58'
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
- [x] #1 The design holds the table, and each row names the code that applies the bound.
- [x] #2 A test reads the schema and fails for a table with an `agent_id` column that the table does not list.
- [x] #3 The delete of an agent removes its rows from each listed table, or the table says why not.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Section 6 of docs/design-machine.md lists the bound and the delete rule of each store; a test compares it with the database schema. The table names what has no limit: the old values and the count of permitted changes. Reviewed by a model of another company. On main as 4ba2e811; the full check passed (7209 app tests). Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
