---
id: TASK-293.10
title: 'Diagnostics: storage by table and by agent'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 17:58'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 527000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: the operator, when the HA repair issue `database_size` shows or the disk gets full, and wants to know which agent and which kind of record fills the database. It is the view that goes with D2.

Today: `diagnostics/database.py` reports only the total. The retention jobs write their counts only to the app log.

Size: medium.

Source: code review of 2026-12-30, feature S10. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A diagnostics route returns the used bytes for each table and, for a table with `agent_id`, the first agents by bytes. It runs in a worker with a time bound.
- [ ] #2 The answer holds the time and the deleted counts of the last run of each retention job.
- [ ] #3 The Diagnostics page shows both.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
