---
id: TASK-293.1
title: 'Chat: the operator stops a running turn'
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-30 04:50'
updated_date: '2026-12-30 17:44'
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
- [ ] #1 A control on a running item ends the turn within 10 s; the machine keeps running.
- [ ] #2 The item ends with a state that says who stopped it, and it does not run again.
- [ ] #3 The agent posts no answer for it, and the next item starts.
- [ ] #4 The channel contract describes the signal, so that an agent with its own program can follow it.
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
The work is part of TASK-295.2 (agent-cli).
<!-- SECTION:NOTES:END -->
