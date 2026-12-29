---
id: TASK-264.5
title: 'Playground: a complete mock of the contract with hagent'
status: To Do
assignee: []
created_date: '2026-12-23 22:37'
updated_date: '2026-12-29 08:38'
labels: []
dependencies: []
parent_task_id: TASK-264
priority: low
ordinal: 407000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator wants this later, not now (2026-12-23). The stand-in for hagent in the playground (playground/hub.py in hagent-default-template) has only the routes that the default agent uses, and hagent-cli is a placeholder that fails. Make the stand-in a complete mock of the contract: each channel route, the files in /hagent/run and the real hagent-cli. Home Assistant needs mock data too. Then an agent that works only through hagent-cli can run in the playground. Related idea, not decided: replace post_message, ask_operator, request_ha_scope and tell_operator with hagent-cli, so that the agent has only shell and end_silently. It needs this mock, or at least message post, message ask and request create.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 The real hagent-cli works in the playground
- [ ] #2 A test compares the routes of the mock with the routes of the channel, so a new route cannot stay missing
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The four tools are gone since template commit 8a84205, so the playground cannot send a message, a question or a request now. A trial with the real hagent-cli in the playground worked with no change of the stand-in for: self get, message post, message ask, request create.

2026-12-29: TASK-281.2 replaces this idea: the playground runs the real app and the real hagent-cli, so a mock of the contract is not necessary. The operator decides if this task is cancelled.
<!-- SECTION:NOTES:END -->
