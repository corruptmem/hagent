---
id: TASK-293.11
title: 'Guardrail: the most HA changes of an agent in 60 s'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 17:58'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 528000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator whose agent controls real devices (a relay, a heat pump, a cover). A program error in the machine can switch a device many times in a second.

Today: the only bound is 600 HA calls of all kinds in 60 s (`machine/ha_api.py:97`). `guardrails.max_output_changes` limits output values only.

Size: small.

Source: code review of 2026-12-30, feature S11. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A field `guardrails.max_ha_changes` limits the calls on the control path in 60 s; reads do not count.
- [ ] #2 A call past the bound fails with `rate_limited`, and HA gets nothing.
- [ ] #3 The UI shows the field, and `docs/api.md` describes it.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "scope"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
