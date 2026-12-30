---
id: TASK-292.34
title: >-
  Machines: finish a cut revert, start the channels first, and end a stuck
  terminal
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 18:23'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 506000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Three low findings in the life of a machine.

Source: code review of 2026-12-30, findings F54, F55, F56. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 After an app stop in the middle of a revert, the next start finishes the revert and sends the wake to the agent.
- [x] #2 At the app start, one slow machine does not delay the channels of the other agents: they answer within 5 s.
- [x] #3 A terminal whose input waits 10 s ends, and its slot is free.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "life"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
An interrupted revert goes on at the next start and wakes the agent one time. One slow machine does not hold the channels of others. A stuck terminal ends after 10 s. Reviewed by a model of another company. On main as 3fb2dd99 with the full check. Not live yet.
<!-- SECTION:FINAL_SUMMARY:END -->
