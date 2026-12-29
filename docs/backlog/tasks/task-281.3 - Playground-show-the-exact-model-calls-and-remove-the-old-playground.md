---
id: TASK-281.3
title: 'Playground: show the exact model calls, and remove the old playground'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-29 13:57'
updated_date: '2026-12-29 15:35'
labels:
  - machine
  - tooling
dependencies: []
parent_task_id: TASK-281
priority: high
type: feature
ordinal: 457000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The operator decided on 2026-12-29: the playground gets a view of the exact model calls, as the old playground of the default agent has (components/default-template/playground, TASK-264.4). A recorder stands between the app and the model provider, so it records what the provider gets and gives, for the scripted model and for a real one. The operator accepts that the container of the recorder sees the provider key. Then the old playground is not necessary and goes. The scenes (mise run scenes) must stay usable.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The playground has a page with the instructions, the tools, each input item and each output item of each model call, for each agent
- [x] #2 A call that changes the known history starts a fork with a link to the history before the change
- [x] #3 A test rebuilds each request and each response from the data of the page, for the three APIs
- [x] #4 The provider key is not in the page, the recorded data or the logs; a test shows it
- [x] #5 The recorder streams an answer to the app without a wait for its end, and a fault of the record does not break the call
- [x] #6 The old playground is gone, the scenes still run, and the documents name one playground
<!-- AC:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The playground has a page with the exact model calls of each agent. A recorder stands between the app and the provider. When a provider sends the key back, the recorder shows and stores no body for this call. The old playground is gone and the scenes have their own folder. Landed in add3ea4a. Verified: the full check (6482 app tests), playground:test (19), the scenes in containers with the scripted model, and three reviews by another company. Not checked: a real provider with a real key.
<!-- SECTION:FINAL_SUMMARY:END -->
