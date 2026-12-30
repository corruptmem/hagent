---
id: TASK-293.12
title: Warn when the provider spend and the recorded spend of a day differ
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 18:15'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: low
type: feature
ordinal: 529000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator whose agents write their own code. The meter can be wrong in ways that nobody sees (F2, F3). The provider balance is the one number that a machine cannot change.

Today: `providers/credits.py` reads `total_credits` and `total_usage` of OpenRouter each 15 minutes, only for the `low_credit` repair issue. Nothing compares sums.

Size: medium.

Source: code review of 2026-12-30, feature S12. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 For OpenRouter the app stores `total_usage` at each read and computes the change for each budget day.
- [ ] #2 When the change is above the recorded OpenRouter cost of that day by more than a setting, HA shows a repair issue with both numbers.
- [ ] #3 The cost view shows both numbers for each day, and "not compared" for a provider with no balance endpoint.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "relay"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
