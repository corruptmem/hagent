---
id: TASK-266.2
title: 'Named inboxes: triggers and replies can name their inbox'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-24 00:06'
updated_date: '2026-12-24 00:57'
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
- [ ] #1 A trigger can name an inbox, and its items go there
- [ ] #2 A question can name an inbox: its answer and its expiry go there
- [ ] #3 An access request can name an inbox: the decision and the expiry go there
- [ ] #4 Each other source of items either takes an inbox name, or the design says why it always uses `default`
- [ ] #5 With no name, each item goes to `default`
- [ ] #6 Two triggers with different inboxes never merge their items
- [ ] #7 Chat messages of the operator go to `default`
- [ ] #8 The commands of hagent-cli that cause a later item take the inbox name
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
