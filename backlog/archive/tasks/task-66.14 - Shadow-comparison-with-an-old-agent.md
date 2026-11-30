---
id: TASK-66.14
title: Shadow comparison with an old agent
status: To Do
assignee: []
created_date: '2026-11-28 04:39'
updated_date: '2026-11-30 15:23'
labels:
  - code-first
dependencies:
  - TASK-66.7
  - TASK-66.13
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: feature
ordinal: 91000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Let the operator pair entities or outputs of an old agent with outputs or would-be write targets of a shadow code agent, and show values over time, differences, agreement within a tolerance, and the HA writes of both side by side (design section 16). Give the same data to the conversation as `shadow.compare`.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 With `code_agents` off, no behaviour changes, and a test proves it
- [ ] #2 For each pair, the API returns aligned time series, the difference and the agreement share for a chosen period and tolerance
- [ ] #3 `shadow.compare` returns only pairs of the calling agent
- [ ] #4 The comparison is generic: no code names a use case
- [ ] #5 The comparison report includes the shadow output values and would-be writes of the shadow agent
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Operator decision 2026-11-30: shadow comparison is not part of the hagent product. A local operator script outside the repository compares live audit writes with shadow writes through the existing API (audit and shadow/writes routes).
<!-- SECTION:NOTES:END -->
