---
id: TASK-293.1
title: 'Chat: the operator stops a running turn'
status: Done
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 22:26'
labels:
  - review
  - idea
dependencies: []
parent_task_id: TASK-293
priority: medium
type: feature
ordinal: 518000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Who and when: an operator who sees in the chat that the agent does the wrong work or spends money. A turn of the default agent can make 500 model requests in 2 hours.

Today: the only stop is the stop of the whole machine. The item then waits and runs again at the next start (`docs/design.md:1110`). `machine/chat_api.py` has only `inbox/{item_id}/remove` for an item that waits.

Size: medium (one channel signal or inbox state in the app, a cancel of the task of the item in `components/default-template/agentd/src/agentd/worker.py`, a control in the chat).

Source: code review of 2026-12-30, feature S1. The operator has not selected this idea yet.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A control on a running item ends the turn within 10 s; the machine keeps running.
- [x] #2 The item ends with a state that says who stopped it, and it does not run again.
- [x] #3 The agent posts no answer for it, and the next item starts.
- [x] #4 The channel contract describes the signal, so that an agent with its own program can follow it.
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The work is part of TASK-295.2 (agent-cli).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The operator can stop a running turn from the chat, and the machine goes on. The app decides between the stop and the answer in one transaction. Known limit: a stop in the moment when the agent posts to a room or an inbox comes too late for that post. It works only for an agent with the new image; design-machine.md describes the signal for other programs. On main in 72d086a0.
<!-- SECTION:FINAL_SUMMARY:END -->
