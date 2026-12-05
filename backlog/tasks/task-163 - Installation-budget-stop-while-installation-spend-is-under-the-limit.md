---
id: TASK-163
title: Installation budget stop while installation spend is under the limit
status: To Do
assignee: []
created_date: '2026-12-05 18:16'
labels:
  - bug
  - budget
dependencies: []
ordinal: 206000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
On 2026-12-05 at 17:28 UTC a conversation turn of the Heating Controller (code) agent ended with 'budget: BudgetExceededError: daily budget of the installation is spent', although api/inspect/cost showed about 53 USD spent of the 120 USD installation budget that day. A resume turn then started 24 s later, which also contradicts a spent budget. Find the cause (reservation size, day boundary, which meter, or a wrong error label) and fix it.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The cause is found and written in the task notes with evidence
- [ ] #2 A turn stops on the installation budget only when the installation spend plus reservations reaches the limit, and the error names the budget that was really reached
- [ ] #3 A test reproduces the false stop and passes after the fix
<!-- AC:END -->
