---
id: TASK-292.38
title: 'hagent-cli: four small faults'
status: To Do
assignee: []
created_date: '2026-12-30 04:49'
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
- [ ] #1 Each text output replaces control characters.
- [ ] #2 The lowest documented `--expires-at` value is accepted.
- [ ] #3 A very large `--for` value gives a usage error.
- [ ] #4 The help of `proposal bundle` gives the correct meaning of `not_ready`.
<!-- AC:END -->
