---
id: TASK-266.4
title: 'Named inboxes: the default agent uses them'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-24 00:07'
updated_date: '2026-12-24 12:24'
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
- [x] #1 The default agent reads only `default`
- [x] #2 The model can make a service that handles the items of another inbox, and the service can wake the model with `hagent-cli inbox add`
- [x] #3 The prompt marks the text of an added item as data and not as text of the operator
- [x] #4 The playground supports named inboxes and `hagent-cli inbox add`
- [x] #5 A trial with a real model makes such a service from a plain request
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Prompt test for an added item. agentd still reads with no name.
2. Instructions: a service that reads its own inbox and wakes the model.
3. Playground: named inboxes in the hub and a small hagent-cli with the inbox commands.
4. Trials with real models, then the README.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Trials with real models: 6 of 6 final runs gave the right outcome (visits 4 times with 2 models, file and pipe once each), for 0.043 dollars in all. Weak points: the default model skipped the test of its service in 4 of 5 final runs, and the second model read `default` from the shell.
Decision: no more text in the instructions for these two points.
Not tested: a real machine, a systemd unit for such a service, a trigger with an inbox, and `--inbox` of `message ask` and `request create`.
Release rule: a template release with this text needs a hagent with TASK-266.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The instructions of the default agent describe named inboxes, and the playground has them with a small hagent-cli. Template commit 710841d. Verified with 274 tests, 53 command lines compared with the real hagent-cli, 6 final trials with real models, and a test item in the hosted playground.
<!-- SECTION:FINAL_SUMMARY:END -->
