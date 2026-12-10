---
id: TASK-210.9
title: Machine status values and state records
status: To Do
assignee: []
created_date: '2026-12-09 08:12'
updated_date: '2026-12-10 01:39'
labels:
  - harness
  - app
dependencies:
  - TASK-210.4
parent_task_id: TASK-210
priority: medium
ordinal: 280000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Moved from TASK-210.4 (open question 1): the machine status values and state records of design-machine section 13: start, stop, crash and OOM records with audit origin machine, the status sensor and Report. Also the Hagent-Run grouping of channel calls.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each machine state change (start, stop, crash, OOM) writes a record that Inspect and Report show (test)
- [ ] #2 The agent status sensor shows the machine status values of section 13 (test)
- [ ] #3 Channel calls with a Hagent-Run header group under one run in Inspect (test)
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
2026-12-10: AC #3 (Hagent-Run grouping) may be replaced by the OTel trace context of TASK-210.18.
<!-- SECTION:NOTES:END -->
