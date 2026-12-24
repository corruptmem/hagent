---
id: TASK-266.4
title: 'Named inboxes: the default agent uses them'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-24 00:07'
updated_date: '2026-12-24 01:28'
labels: []
dependencies:
  - TASK-266.1
  - TASK-266.2
parent_task_id: TASK-266
priority: medium
type: feature
ordinal: 420000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The default agent (repository hagent-default-template) keeps the inbox `default` for the model. Its instructions tell the model how to make a service that reads another inbox, and how such a service wakes the model. The playground supports the same commands, so that a person can try this without hagent.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The default agent reads only `default`
- [ ] #2 The model can make a service that handles the items of another inbox, and the service can wake the model with `hagent-cli inbox add`
- [ ] #3 The prompt marks the text of an added item as data and not as text of the operator
- [ ] #4 The playground supports named inboxes and `hagent-cli inbox add`
- [ ] #5 A trial with a real model makes such a service from a plain request
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Prompt test for an added item. agentd still reads with no name.
2. Instructions: a service that reads its own inbox and wakes the model.
3. Playground: named inboxes in the hub and a small hagent-cli with the inbox commands.
4. Trials with real models, then the README.
<!-- SECTION:PLAN:END -->
