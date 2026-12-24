---
id: TASK-266.2
title: 'Named inboxes: triggers and replies can name their inbox'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-24 00:06'
updated_date: '2026-12-24 01:27'
labels: []
dependencies:
  - TASK-266.1
references:
  - docs/design-machine.md
parent_task_id: TASK-266
priority: medium
type: feature
ordinal: 418000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Each setting or call that causes a later inbox item can name the inbox of that item. Examples: a trigger, an invocation from an automation, a question to the operator and an access request. Work on this task starts with a list of all sources of inbox items in the app.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A trigger can name an inbox, and its items go there
- [x] #2 A question can name an inbox: its answer and its expiry go there
- [x] #3 An access request can name an inbox: the decision and the expiry go there
- [x] #4 Each other source of items either takes an inbox name, or the design says why it always uses `default`
- [x] #5 With no name, each item goes to `default`
- [x] #6 Two triggers with different inboxes never merge their items
- [x] #7 Chat messages of the operator go to `default`
- [x] #8 The commands of hagent-cli that cause a later item take the inbox name
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. List each source of inbox items, with its rule, in the design.
2. Triggers, schedules, subscriptions and invocations take an inbox name. The merge key includes it.
3. A question and an access request store the name. The answer, the decision and the expiry use it.
4. An item for an inbox other than `default` does not wait for the model budget or for a turn.
5. hagent-cli and the trigger form of the UI take the name.
6. Tests, then the design, the API document and the change fragment.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Decisions: the router has one queue for each inbox, so an inbox that nobody reads never blocks another one. The minimum interval between trigger runs is only for `default`. Peers, AI Task and app wakes always use `default` (table in design-machine 5.7.6). The operator sets the inbox of a trigger on /subscriptions, because the channel has no route for triggers. An approval that goes to a named inbox gives `default` no item: the service tells the model. `hagent.invoke` has the field `inbox`, link revision 19.
The full check found a race of the Incus wait that was there before: the client and Incus had the same time limit. Fixed here.
Not tested: a live Home Assistant, a real machine, and the statement that no budget check stands before the inbox (from a read of the code).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Triggers, `hagent.invoke`, questions and access requests can name an inbox, and their later items go there. Each other source uses `default`, with the reason in the design. Verified with tests/test_machine_inbox_routing.py, the scheduler, router, CLI, integration and web tests, and the full check (4546 app tests; the one failed test, a file name, passed after the rename).
<!-- SECTION:FINAL_SUMMARY:END -->
