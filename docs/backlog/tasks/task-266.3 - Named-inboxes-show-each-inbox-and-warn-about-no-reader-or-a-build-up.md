---
id: TASK-266.3
title: 'Named inboxes: show each inbox, and warn about no reader or a build-up'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-24 00:07'
updated_date: '2026-12-24 02:03'
labels: []
dependencies:
  - TASK-266.1
references:
  - docs/design-machine.md
  - docs/api.md
parent_task_id: TASK-266
priority: medium
type: feature
ordinal: 419000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
An inbox exists from its first use, so a wrong name makes an inbox that nobody reads. The operator must see this. TASK-210.33 gives a warning for an agent that does not read its inbox. This task extends it to each inbox, and adds a warning for items that build up while a program reads them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The inbox panel shows the inbox of each item, and the count of waiting items of each inbox
- [x] #2 A warning names an inbox that has waiting items and no reader
- [x] #3 A warning names an inbox where items build up although a program reads it
- [x] #4 A short burst that the reader clears gives no warning
- [x] #5 Items that wait for the budget give no build-up warning
- [x] #6 A warning ends when its cause ends
- [x] #7 docs/api.md describes the changed routes
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Extend the warning of TASK-210.33 to each inbox with waiting items.
2. Build-up warning from the age and count of queued items.
3. The inbox panel names the inbox of each item and counts each inbox.
4. A bound on the stored ended events of each agent.
5. Tests, a look at the panel at phone and desktop width, then the documents.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions: build-up means that 20 queued items each wait for 30 minutes or longer. The warning of no reader comes after 5 minutes for each inbox, so a program that reads by a slow timer gets it between two reads. A spent budget hides a build-up. The inbox box shows at most 3 problems. Ended events of one agent have a bound of 1 GiB: the oldest go first, and their keys are then free. `running` of the status sensor counts only `default`.
Not tested: a real machine, a real phone, and the time of a first trim at the full 1 GiB.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The inbox panel counts each inbox and names it in each row. Warnings name an inbox with no reader and an inbox where items build up. Stored ended events have a bound. The inbox of a trigger is a text line that opens a field. Verified with tests/test_machine_inbox_problems.py, the web tests, screenshots at phone and desktop width, and the full check (4567 app tests, 776 web tests).
<!-- SECTION:FINAL_SUMMARY:END -->
