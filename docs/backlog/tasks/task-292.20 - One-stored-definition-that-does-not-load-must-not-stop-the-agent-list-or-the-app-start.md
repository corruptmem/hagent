---
id: TASK-292.20
title: >-
  One stored definition that does not load must not stop the agent list or the
  app start
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:47'
updated_date: '2026-12-30 19:26'
labels:
  - review
dependencies: []
parent_task_id: TASK-292
priority: medium
type: bug
ordinal: 492000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The store validates all definitions together, so one bad row stops all of them. A stricter rule in a later release has the same effect.

Source: code review of 2026-12-30, finding F21. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A definition with a number that is not finite is refused with HTTP 400.
- [x] #2 A save whose stored text does not load again is rolled back.
- [x] #3 With one stored definition that does not load, the app starts, the list shows the other agents, and the operator can delete or restore the bad one.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "router"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A definition that does not load no longer stops the app. The API refuses numbers that are not finite, a save that does not load again is rolled back, and the operator can restore or delete the bad agent. Its machine stops and stays. Proof: test_stored_definitions.py. A model of another company reviewed it. On main in bb2770cb.
<!-- SECTION:FINAL_SUMMARY:END -->
