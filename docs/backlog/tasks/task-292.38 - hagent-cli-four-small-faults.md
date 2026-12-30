---
id: TASK-292.38
title: 'hagent-cli: four small faults'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:49'
updated_date: '2026-12-30 18:31'
labels:
  - review
  - cli
dependencies: []
parent_task_id: TASK-292
priority: low
type: bug
ordinal: 510000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Low findings with small fixes.

Source: code review of 2026-12-30, finding F72. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 Each text output replaces control characters.
- [x] #2 The lowest documented `--expires-at` value is accepted.
- [x] #3 A very large `--for` value gives a usage error.
- [x] #4 The help of `proposal bundle` gives the correct meaning of `not_ready`.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "cli"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Text outputs of hagent-cli replace control characters, times have clear limits, and the help is right. Reviewed by a model of another company. On main as c3fce070 with the full check (7844 app tests). Not live yet; the default agent needs a new image.
<!-- SECTION:FINAL_SUMMARY:END -->
