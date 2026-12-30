---
id: TASK-292.44
title: 'Model relay: the reservation is the most that a call can cost'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 16:19'
labels:
  - review
  - security
dependencies: []
parent_task_id: TASK-292
priority: medium
type: enhancement
ordinal: 516000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The reservation of a call can be lower than its cost. Parallel calls can then pass the budget.

Source: code review of 2026-12-30, finding D4. The private review report holds the places in the code and the proof.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A relayed request with no output limit goes to the provider with the limit that the app reserved.
- [ ] #2 The reservation counts `n`.
- [ ] #3 A direct OpenAI chat stream always carries `include_usage`, and the client that did not ask for it does not see the usage chunk.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Check the finding on main. 2. Write a test that shows the fault or the new behaviour. 3. Build it (helper for the area "relay"). 4. Review by a model of another company, full check, land.
<!-- SECTION:PLAN:END -->
