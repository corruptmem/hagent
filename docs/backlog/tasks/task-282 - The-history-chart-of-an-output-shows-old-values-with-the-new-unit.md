---
id: TASK-282
title: The history chart of an output shows old values with the new unit
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-29 13:57'
updated_date: '2026-12-29 17:23'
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
- [ ] #1 The chart never shows a value with a unit that the value did not have
- [ ] #2 A test changes a unit and reads the history before and after the change
<!-- AC:END -->
