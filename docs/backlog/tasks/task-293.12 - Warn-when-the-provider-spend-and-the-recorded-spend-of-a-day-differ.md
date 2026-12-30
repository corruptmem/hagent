---
id: TASK-293.12
title: Warn when the provider spend and the recorded spend of a day differ
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:51'
updated_date: '2026-12-30 19:52'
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
- [x] #1 For OpenRouter the app stores `total_usage` at each read and computes the change for each budget day.
- [x] #2 When the change is above the recorded OpenRouter cost of that day by more than a setting, HA shows a repair issue with both numbers.
- [x] #3 The cost view shows both numbers for each day, and "not compared" for a provider with no balance endpoint.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "relay"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
For OpenRouter the app compares the spend that the provider reports with the recorded cost of the same interval, for each budget day. A difference above the setting (1 USD) gives a repair issue in Home Assistant, and the cost view shows both numbers. OpenRouter reports the whole account, so other programs on the account count too. The integration needs the update to show the issue. On main in 4e4b6e01.
<!-- SECTION:FINAL_SUMMARY:END -->
