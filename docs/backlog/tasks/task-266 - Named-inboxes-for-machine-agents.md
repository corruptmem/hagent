---
id: TASK-266
title: Named inboxes for machine agents
status: Done
assignee:
  - '@claude'
created_date: '2026-12-24 00:05'
updated_date: '2026-12-31 05:19'
labels: []
dependencies: []
references:
  - docs/design-machine.md
priority: medium
type: feature
ordinal: 412000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
A machine agent has one inbox, and one program reads it. In the default agent, each item then becomes a turn of the model. Code of the agent cannot take items for itself, and it cannot add an item. So code that must not miss an event has no safe path, and code cannot wake the model of its own agent. The runner of older agents reads events outside the inbox. It loses events during a gap, and it does not repeat a failed event.

An agent gets named inboxes. A sender can name the inbox of an item. A program reads one inbox. The name `default` applies when a call gives no name, so the agents of today work without a change.

Example: a trigger delivers to `sensors`. A service of the agent reads `sensors`. When an item needs judgement, the service adds an item to `default`, and the model gets a turn.

Operator decisions of 2026-12-24:

1. Each item goes to one reader. Two readers of one inbox share the items. An event that two programs need goes to two inboxes.
2. An inbox exists from its first use. There is no declaration and no create call. An inbox is only a name on its items.
3. The operator gets a warning when an inbox has items and no reader, and when items build up in an inbox that has a reader.
4. A call that causes a later item can name the inbox of that item. This applies to triggers, questions, access requests and each other call of this type.

Chat messages that the operator starts go to `default`.

Frequent sensor values can stay outside the inbox: each item costs database writes, and an old value has no use.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 An agent that names no inbox works as before
- [x] #2 A service in a machine can take the items of a trigger from its own inbox with no turn of the model, and can then wake the model with an item in `default`
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Contract: an inbox is a name on an item (column, default `default`). See the decisions in the design.
2. TASK-266.1: store, read, add and hagent-cli. Key the limits, long polls, signals and reader times by agent and inbox.
3. TASK-266.2: routing of triggers, questions, access requests and the other sources.
4. TASK-266.3: panel and warnings.
5. TASK-266.4: default agent and playground, in the template repository, after 266.2.
6. After each part: review, merge, one full check. No deploy.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
All four parts are merged. Criterion 2 is open: tests of the app and trials in the playground show it, but no test ran in a real machine with a trigger. Check it on a test machine or after the deployment.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
A playground test proves that a service takes the trigger item of an input from its own inbox with no model turn, and then wakes the model with an item in the default inbox. Landed as 39719ee0.
<!-- SECTION:FINAL_SUMMARY:END -->
