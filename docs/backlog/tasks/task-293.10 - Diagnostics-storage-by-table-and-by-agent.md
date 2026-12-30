---
id: TASK-293.10
title: 'Diagnostics: storage by table and by agent'
status: To Do
assignee: []
created_date: '2026-12-30 04:51'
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
