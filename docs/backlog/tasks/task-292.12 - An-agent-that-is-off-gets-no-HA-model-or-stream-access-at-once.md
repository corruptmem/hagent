---
id: TASK-292.12
title: 'An agent that is off gets no HA, model or stream access at once'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 18:23'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 484000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The access must end at the off switch, not at the stop of the machine.

Source: code review of 2026-12-30, finding F13. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After the off switch, an HA service call and a model call on the channel get an error, and HA and the provider get nothing, also while the machine still runs.
- [x] #2 The open HA WebSockets and radio streams of the agent end at the off switch.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The off switch closes the channel first: new and open calls to HA and the model providers end, also while the machine still runs. Reviewed by a model of another company. On main as 3fb2dd99 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
