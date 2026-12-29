---
id: TASK-282
title: The history chart of an output shows old values with the new unit
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 13:57'
updated_date: '2026-12-29 18:00'
labels:
  - web
dependencies: []
priority: medium
type: bug
ordinal: 459000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-279 clears the value of an output when its unit changes. The history keeps the old points, and the chart shows them with the new unit. So a person reads wrong values. The review of TASK-279 found this.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The chart never shows a value with a unit that the value did not have
- [x] #2 A test changes a unit and reads the history before and after the change
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Landed 281cb1f3. Each write stores the unit of that time (migration 20261229172532, no row changes). The history shows one chart for each unit. Old rows show as 'Values with no recorded unit' until 100 newer writes exist. A write that was checked in the old unit fails with 409 conflict. Open limit: a program that prepares a number for the old unit and sends it after the change still gets the new unit, because the request names no unit.
<!-- SECTION:FINAL_SUMMARY:END -->
