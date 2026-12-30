---
id: TASK-293.10
title: 'Diagnostics: storage by table and by agent'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 19:33'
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
- [x] #1 A diagnostics route returns the used bytes for each table and, for a table with `agent_id`, the first agents by bytes. It runs in a worker with a time bound.
- [x] #2 The answer holds the time and the deleted counts of the last run of each retention job.
- [x] #3 The Diagnostics page shows both.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "stores"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The Diagnostics page shows the size of each table, the largest agents and the last run of each retention job. The read ends within 2 s on a database of 10 GB. Sizes for each agent are exact for the chat and the rooms and an estimate ('about') for other tables. Proof: test_storage_report.py, Diagnostics.test.tsx. On main in f7edcdd7.
<!-- SECTION:FINAL_SUMMARY:END -->
