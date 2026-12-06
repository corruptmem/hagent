---
id: TASK-175
title: Estimate the cost of a billable provider call that records none
status: To Do
assignee: []
created_date: '2026-12-06 03:27'
labels:
  - providers
  - cost
dependencies: []
priority: low
ordinal: 218000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Follow-up of TASK-169. A cancelled or timed-out unstreamed request, a stream cancelled before its first chunk, and an in-stream error event after hidden reasoning with no visible output record cost_source none with cost 0. The provider can bill these calls.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 Each case records cost_source estimated with the TASK-169 rule (reserved input at the uncached rate plus an output estimate, at most the reservation), or a documented reason per provider why it bills nothing.
- [ ] #2 Tests cover each case; docs match.
<!-- AC:END -->
